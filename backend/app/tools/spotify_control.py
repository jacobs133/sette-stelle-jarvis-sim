"""Controllo Spotify verificabile con Media Session Windows, Web API opzionale e UI Automation (JARVIS v0.4.6).

Principi non negoziabili:
- Nessuna dichiarazione di successo falsa: la riproduzione è ``completed``/``verified=True``
  SOLO quando Windows Media Session (GSMTC) o Spotify Web API confermano lo stato reale
  e (se specificato un brano) una corrispondenza plausibile con il titolo/artista attivo.
- Nessuna API key o token hardcoded: la Spotify Web API è opzionale e viene usata solo
  se l'utente fornisce localmente un token esplicito tramite ambiente/configurazione.
- Nessun ``shell=True``, nessun privilegio amministrativo.
- Su sistemi non Windows (o senza API attiva), restituisce stati onesti
  (``unavailable`` / ``partially_completed``) senza fingere che la musica sia partita.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from typing import Any

from app.tools.app_launcher import WindowsAppLauncher
from app.tools.lifecycle import KillSwitchController

_TOKEN_CLEAN_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_NOISE_WORDS = frozenset(
    {
        "su", "spotify", "metti", "riproduci", "avvia", "fammi", "sentire", "ascoltare",
        "la", "il", "lo", "le", "gli", "un", "una", "di", "del", "della", "dei", "da",
        "by", "play", "song", "track", "brano", "canzone", "musica", "playlist", "album",
        "per", "favore", "please",
    }
)


def _tokenize(text: str) -> set[str]:
    cleaned = _TOKEN_CLEAN_RE.sub(" ", (text or "").lower())
    return {tok for tok in cleaned.split() if len(tok) >= 2 and tok not in _NOISE_WORDS}


def score_track_match(query: str, title: str, artist: str = "", album: str = "") -> float:
    """Calcola uno score [0..1] di corrispondenza semantica tra richiesta e brano reale."""
    q_low = (query or "").strip().lower()
    t_low = (title or "").strip().lower()
    a_low = (artist or "").strip().lower()
    al_low = (album or "").strip().lower()
    if not q_low or not t_low:
        return 0.0
    combined = f"{t_low} {a_low} {al_low}".strip()
    if q_low == t_low or q_low in combined:
        return 1.0
    q_tokens = _tokenize(q_low)
    if not q_tokens:
        return 0.0
    c_tokens = _tokenize(combined)
    overlap = len(q_tokens & c_tokens)
    if overlap == 0:
        return 0.0
    return round(min(1.0, overlap / len(q_tokens)), 3)


def _get_windows_media_session_sync(*, timeout: float = 5.0) -> dict[str, Any]:
    """Interroga Windows GlobalSystemMediaTransportControlsSessionManager (non-admin)."""
    if sys.platform != "win32":
        return {"available": False, "reason": "windows_only", "sessions": []}
    ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if not ps:
        return {"available": False, "reason": "powershell_missing", "sessions": []}

    ps_script = (
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
        "$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]; "
        "function Await($op, $t) { "
        "$m = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 } | Select-Object -First 1; "
        "$task = $m.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(); return $task.Result }; "
        "$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]); "
        "$sessions = @(); "
        "foreach ($s in $mgr.GetSessions()) { "
        "  try { "
        "    $props = Await ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties]); "
        "    $info = $s.GetPlaybackInfo(); "
        "    $sessions += [PSCustomObject]@{ "
        "      app_id = [string]$s.SourceAppUserModelId; "
        "      title = [string]$props.Title; "
        "      artist = [string]$props.Artist; "
        "      album = [string]$props.AlbumTitle; "
        "      playback_status = [string]$info.PlaybackStatus "
        "    } "
        "  } catch {} "
        "}; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$sessions | ConvertTo-Json -Compress -Depth 3"
    )
    try:
        res = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode != 0:
            return {
                "available": False,
                "reason": (res.stderr or "media_session_error").strip()[:200],
                "sessions": [],
            }
        raw = (res.stdout or "").strip()
        if not raw:
            return {"available": True, "sessions": []}
        parsed = json.loads(raw)
        items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
        return {"available": True, "sessions": items}
    except Exception as exc:
        return {"available": False, "reason": str(exc)[:180], "sessions": []}


def _find_spotify_session(session_data: dict[str, Any]) -> dict[str, Any] | None:
    sessions = session_data.get("sessions") or []
    for s in sessions:
        if not isinstance(s, dict):
            continue
        app_id = str(s.get("app_id") or "").lower()
        if "spotify" in app_id:
            return s
    return None


def _read_spotify_window_hint_sync() -> dict[str, Any] | None:
    """Fallback diagnostico non-admin: legge il titolo finestra SOLO se il processo è Spotify.

    Non imposta mai ``verified=True`` perché il titolo finestra non garantisce lo stato audio reale.
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        matches: list[str] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # type: ignore[attr-defined]
        def _enum(hwnd: int, _lp: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            ln = user32.GetWindowTextLengthW(hwnd)
            if ln <= 0:
                return True
            buf = ctypes.create_unicode_buffer(ln + 1)
            user32.GetWindowTextW(hwnd, buf, ln + 1)
            title = buf.value.strip()
            if not title or " - " not in title or title.lower() in {"spotify", "spotify free", "spotify premium"}:
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value:
                return True
            hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
            if not hproc:
                return True
            try:
                pbuf = ctypes.create_unicode_buffer(512)
                psize = wintypes.DWORD(512)
                if kernel32.QueryFullProcessImageNameW(hproc, 0, pbuf, ctypes.byref(psize)):
                    exe_name = os.path.basename(pbuf.value).lower()
                    if "spotify" in exe_name:
                        matches.append(title)
            finally:
                kernel32.CloseHandle(hproc)
            return True

        user32.EnumWindows(_enum, 0)
        for t in matches:
            artist, track = t.split(" - ", 1)
            if artist.strip() and track.strip():
                return {
                    "ok": False,
                    "verified": False,
                    "status": "partially_completed",
                    "source": "spotify_window_hint",
                    "is_playing": None,
                    "playback_status": "Unknown",
                    "artist": artist.strip(),
                    "title": track.strip(),
                    "warning": "Indizio ricavato dal titolo finestra Spotify senza conferma diretta da Windows Media Session.",
                }
        return None
    except Exception:
        return None


def _control_windows_media_session_sync(action: str, *, spotify_only: bool = False, timeout: float = 5.0) -> dict[str, Any]:
    """Invia Play/Pause/Toggle/Next/Prev tramite Windows Media Session API."""
    if sys.platform != "win32":
        return {"ok": False, "status": "unavailable", "reason": "windows_only"}
    ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if not ps:
        return {"ok": False, "status": "unavailable", "reason": "powershell_missing"}

    method_map = {
        "play": "TryPlayAsync",
        "resume": "TryPlayAsync",
        "pause": "TryPauseAsync",
        "play_pause": "TryTogglePlayPauseAsync",
        "toggle": "TryTogglePlayPauseAsync",
        "next": "TrySkipNextAsync",
        "prev": "TrySkipPreviousAsync",
    }
    method = method_map.get(action.lower())
    if not method:
        return {"ok": False, "status": "failed", "reason": f"unsupported_action:{action}"}

    filter_expr = "$sessions | Where-Object { $_.SourceAppUserModelId -like '*spotify*' } | Select-Object -First 1" if spotify_only else "$mgr.GetCurrentSession()"
    ps_script = (
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
        "$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]; "
        "function Await($op, $t) { "
        "$m = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 } | Select-Object -First 1; "
        "$task = $m.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(); return $task.Result }; "
        "$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]); "
        "$sessions = $mgr.GetSessions(); "
        f"$target = {filter_expr}; "
        "if ($null -eq $target) { Write-Output 'NO_SESSION'; exit 0 }; "
        f"$ok = Await ($target.{method}()) ([bool]); "
        "Write-Output ([string]$ok)"
    )
    try:
        res = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        out = (res.stdout or "").strip()
        if out == "NO_SESSION":
            return {"ok": False, "status": "unavailable", "reason": "no_media_session"}
        if res.returncode == 0 and out.lower() == "true":
            return {"ok": True, "status": "executed", "method": "windows_media_session"}
        return {"ok": False, "status": "failed", "reason": out or (res.stderr or "command_rejected").strip()[:160]}
    except Exception as exc:
        return {"ok": False, "status": "failed", "reason": str(exc)[:180]}


class SpotifyController:
    """Gestore Spotify multi-strategia con verifica reale della riproduzione."""

    def __init__(
        self,
        *,
        launcher: WindowsAppLauncher | None = None,
        kill_switch: KillSwitchController | None = None,
        access_token: str | None = None,
        media_reader: Any | None = None,
        media_controller: Any | None = None,
    ) -> None:
        self._launcher = launcher or WindowsAppLauncher()
        self._ks = kill_switch
        # Token opzionale fornito dall'utente via env/config: mai hardcoded.
        self._access_token = access_token
        self._media_reader = media_reader or _get_windows_media_session_sync
        self._media_controller = media_controller or _control_windows_media_session_sync

    def _effective_token(self) -> str:
        return (self._access_token or os.environ.get("SPOTIFY_ACCESS_TOKEN") or "").strip()

    def _web_api_request(
        self,
        method: str,
        endpoint: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: float = 6.0,
    ) -> dict[str, Any]:
        token = self._effective_token()
        if not token:
            return {"ok": False, "status": "unavailable", "reason": "spotify_token_missing"}
        url = f"https://api.spotify.com/v1{endpoint}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            method=method.upper(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(256 * 1024)
                status_code = getattr(resp, "status", 200)
            if not raw:
                return {"ok": True, "status_code": status_code, "data": {}}
            return {"ok": True, "status_code": status_code, "data": json.loads(raw.decode("utf-8", errors="replace"))}
        except Exception as exc:
            return {"ok": False, "status": "failed", "reason": str(exc)[:200]}

    async def now_playing(self) -> dict[str, Any]:
        """Legge il brano effettivamente in riproduzione su Spotify (Web API o Windows Media Session)."""
        if self._effective_token():
            api_res = await asyncio.to_thread(self._web_api_request, "GET", "/me/player/currently-playing")
            if api_res.get("ok"):
                body = api_res.get("data") or {}
                item = body.get("item") or {}
                artists = ", ".join(str(a.get("name") or "") for a in (item.get("artists") or []) if isinstance(a, dict))
                if item.get("name"):
                    return {
                        "ok": True,
                        "verified": True,
                        "source": "spotify_web_api",
                        "is_playing": bool(body.get("is_playing")),
                        "playback_status": "Playing" if body.get("is_playing") else "Paused",
                        "title": str(item.get("name") or ""),
                        "artist": artists,
                        "album": str((item.get("album") or {}).get("name") or ""),
                        "uri": str(item.get("uri") or ""),
                    }

        session_info = await asyncio.to_thread(self._media_reader)
        if not session_info.get("available"):
            return {
                "ok": False,
                "verified": False,
                "status": "unavailable",
                "reason": str(session_info.get("reason") or "media_session_unavailable"),
            }
        sp = _find_spotify_session(session_info)
        if sp is None:
            hint = await asyncio.to_thread(_read_spotify_window_hint_sync)
            if hint is not None:
                return hint
            return {
                "ok": False,
                "verified": False,
                "status": "unavailable",
                "reason": "Nessuna sessione attiva di Spotify rilevata su Windows.",
            }
        status_raw = str(sp.get("playback_status") or "Unknown")
        return {
            "ok": True,
            "verified": True,
            "source": "windows_media_session",
            "is_playing": status_raw.lower() == "playing",
            "playback_status": status_raw,
            "title": str(sp.get("title") or ""),
            "artist": str(sp.get("artist") or ""),
            "album": str(sp.get("album") or ""),
            "app_id": str(sp.get("app_id") or ""),
        }

    async def control_playback(self, action: str) -> dict[str, Any]:
        """Invia pause/resume/play/next/prev a Spotify e verifica il cambiamento reale."""
        act = action.strip().lower()
        # Strategia 1: Spotify Web API opzionale
        if self._effective_token():
            endpoint_map = {
                "play": ("PUT", "/me/player/play"),
                "resume": ("PUT", "/me/player/play"),
                "pause": ("PUT", "/me/player/pause"),
                "next": ("POST", "/me/player/next"),
                "prev": ("POST", "/me/player/previous"),
            }
            if act in endpoint_map:
                method, ep = endpoint_map[act]
                res = await asyncio.to_thread(self._web_api_request, method, ep)
                if res.get("ok"):
                    await asyncio.sleep(0.4)
                    after = await self.now_playing()
                    verified = bool(after.get("verified"))
                    if act in {"play", "resume"}:
                        verified = verified and bool(after.get("is_playing"))
                    elif act == "pause":
                        verified = verified and not bool(after.get("is_playing"))
                    return {
                        "ok": verified,
                        "verified": verified,
                        "status": "completed" if verified else "partially_completed",
                        "source": "spotify_web_api",
                        "action": act,
                        "now_playing": after if after.get("ok") else None,
                    }

        # Strategia 2: Windows Media Session API + verifica post-azione
        before = await self.now_playing()
        ctrl = await asyncio.to_thread(self._media_controller, act, spotify_only=True)
        if not ctrl.get("ok"):
            return {
                "ok": False,
                "verified": False,
                "status": str(ctrl.get("status") or "unavailable"),
                "source": "windows_media_session",
                "action": act,
                "error": str(ctrl.get("reason") or "Impossibile controllare Spotify."),
            }
        await asyncio.sleep(0.45)
        after = await self.now_playing()
        verified = False
        if after.get("verified"):
            if act in {"play", "resume"}:
                verified = bool(after.get("is_playing"))
            elif act == "pause":
                verified = not bool(after.get("is_playing"))
            elif act in {"next", "prev"}:
                prev_title = str(before.get("title") or "")
                next_title = str(after.get("title") or "")
                verified = bool(next_title) and (not prev_title or next_title != prev_title)
            else:
                verified = True
        return {
            "ok": verified,
            "verified": verified,
            "status": "completed" if verified else "partially_completed",
            "source": "windows_media_session",
            "action": act,
            "now_playing": after if after.get("ok") else None,
            "warning": "" if verified else "Comando inviato a Spotify ma lo stato di riproduzione non ha confermato il cambiamento.",
        }

    async def search_and_play(self, query: str, *, auto_play: bool = True) -> dict[str, Any]:
        """Cerca un brano/artista/playlist su Spotify, avvia la riproduzione e VERIFICA il risultato."""
        term = (query or "").strip()[:160]
        if not term:
            return {"ok": False, "verified": False, "status": "failed", "error": "Query Spotify vuota."}

        # Strategia 1: Spotify Web API (matching preciso anche per omonimi + avvio + verifica reale)
        if self._effective_token():
            qs = urllib.parse.urlencode({"q": term, "type": "track,artist,album,playlist", "limit": 6})
            sres = await asyncio.to_thread(self._web_api_request, "GET", f"/search?{qs}")
            if sres.get("ok"):
                data = sres.get("data") or {}
                candidates: list[dict[str, Any]] = []
                for tr in ((data.get("tracks") or {}).get("items") or []):
                    if not isinstance(tr, dict):
                        continue
                    title = str(tr.get("name") or "")
                    artists = ", ".join(str(a.get("name") or "") for a in (tr.get("artists") or []) if isinstance(a, dict))
                    album = str((tr.get("album") or {}).get("name") or "")
                    score = score_track_match(term, title, artists, album)
                    candidates.append(
                        {
                            "kind": "track",
                            "title": title,
                            "artist": artists,
                            "album": album,
                            "uri": str(tr.get("uri") or ""),
                            "match_score": score,
                        }
                    )
                candidates.sort(key=lambda c: c["match_score"], reverse=True)
                best = candidates[0] if candidates else None
                if best and best.get("uri"):
                    if not auto_play:
                        return {
                            "ok": True,
                            "verified": True,
                            "status": "completed",
                            "source": "spotify_web_api",
                            "query": term,
                            "selected": best,
                            "results": candidates[:5],
                        }
                    play_res = await asyncio.to_thread(
                        self._web_api_request,
                        "PUT",
                        "/me/player/play",
                        payload={"uris": [best["uri"]]},
                    )
                    if play_res.get("ok"):
                        await asyncio.sleep(0.5)
                        after = await self.now_playing()
                        match_score = score_track_match(
                            term,
                            str(after.get("title") or ""),
                            str(after.get("artist") or ""),
                            str(after.get("album") or ""),
                        )
                        verified = bool(after.get("is_playing")) and (
                            after.get("uri") == best["uri"] or match_score >= 0.5
                        )
                        return {
                            "ok": verified,
                            "verified": verified,
                            "status": "completed" if verified else "partially_completed",
                            "source": "spotify_web_api",
                            "query": term,
                            "selected": best,
                            "results": candidates[:5],
                            "now_playing": after if after.get("ok") else None,
                            "warning": "" if verified else "Richiesta inviata a Spotify API ma il brano attivo non è ancora confermato.",
                        }

        # Strategia 2: Desktop Windows 11 (URI spotify:search: + controllo stato reale tramite Media Session)
        uri = f"spotify:search:{urllib.parse.quote(term)}"
        if sys.platform != "win32":
            return {
                "ok": False,
                "verified": False,
                "status": "unavailable",
                "source": "spotify_desktop_uri",
                "query": term,
                "uri": uri,
                "error": "Controllo Spotify desktop disponibile solo su Windows 11 (o configurando Spotify Web API).",
            }

        try:
            os.startfile(uri)  # type: ignore[attr-defined]
        except Exception as exc:
            return {
                "ok": False,
                "verified": False,
                "status": "failed",
                "source": "spotify_desktop_uri",
                "query": term,
                "error": f"Impossibile aprire Spotify: {exc}",
            }

        if not auto_play:
            return {
                "ok": True,
                "verified": False,
                "status": "partially_completed",
                "source": "spotify_desktop_uri",
                "query": term,
                "uri": uri,
                "warning": "Ho aperto la ricerca su Spotify desktop. I risultati visivi vanno selezionati oppure configura un token locale Spotify Web API per la lettura diretta.",
            }

        # Verifica onesta tramite Windows Media Session (mai dichiarare partita una canzone se non confermata!)
        deadline = time.monotonic() + 2.5
        latest: dict[str, Any] = {}
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            latest = await self.now_playing()
            if latest.get("verified") and latest.get("is_playing"):
                score = score_track_match(
                    term,
                    str(latest.get("title") or ""),
                    str(latest.get("artist") or ""),
                    str(latest.get("album") or ""),
                )
                if score >= 0.5:
                    return {
                        "ok": True,
                        "verified": True,
                        "status": "completed",
                        "source": "windows_media_session",
                        "query": term,
                        "uri": uri,
                        "now_playing": latest,
                        "match_score": score,
                    }

        return {
            "ok": False,
            "verified": False,
            "status": "partially_completed",
            "source": "spotify_desktop_uri",
            "query": term,
            "uri": uri,
            "now_playing": latest if latest.get("ok") else None,
            "warning": (
                f"Ho aperto Spotify sulla ricerca '{term}', ma non posso confermare automaticamente che il brano "
                "sia stato selezionato e avviato (nessuna conferma da Windows Media Session; per controllo diretto "
                "di selezione e riproduzione è opzionale un token locale Spotify Web API)."
            ),
        }
