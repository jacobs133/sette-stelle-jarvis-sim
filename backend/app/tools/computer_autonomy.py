"""Adattatori di Computer Autonomy per Windows 11 con stato reale di disponibilità (JARVIS v0.4.3).

Garanzie di sicurezza non negoziabili:
- Nessun ``shell=True``, nessun bypass UAC, nessuna esfiltrazione verso servizi cloud.
- Tutte le operazioni su file passano rigorosamente da ``PathGuard`` (mai fuori dalle cartelle autorizzate).
- ``os.input_control`` e ``os.clipboard`` restano sempre ``HIGH`` (richiedono approvazione GUI esplicita).
- ``os.clipboard`` redige automaticamente segreti, token e password tramite ``redact_secrets()``.
- ``os.app_action`` valida schemi URI sicuri (solo HTTPS per browser, ``spotify:search:`` sanificato)
  e per Discord consente esclusivamente apertura/bozza locale (MAI invio automatico).
- Su piattaforme non-Windows o con dipendenze opzionali mancanti, ogni tool riporta ``unavailable`` onestamente.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.security.auth import redact_secrets
from app.security.path_guard import PathGuard
from app.tools.app_adapters import ApplicationAdapterRegistry, build_default_app_adapter_registry
from app.tools.app_launcher import WindowsAppLauncher
from app.tools.base import ToolAdapter, ToolAvailability, ToolContext, ToolExecutionError, ToolResult, ToolSpec
from app.tools.lifecycle import KillSwitchController
from app.tools.spotify_control import SpotifyController
from app.tools.win32_helpers import build_win32_input_types, enable_dpi_awareness, run_powershell_utf8
from app.tools.windows_paths import friendly_path_error, resolve_known_folder, resolve_path_or_alias

_DEFAULT_ORGANIZE_CATEGORIES: dict[str, tuple[str, ...]] = {
    "Documenti": (".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".odt", ".xls", ".xlsx", ".csv", ".ppt", ".pptx"),
    "Immagini": (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico", ".tiff"),
    "Video": (".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm", ".m4v"),
    "Audio": (".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma"),
    "Archivi": (".zip", ".rar", ".7z", ".tar", ".gz", ".bz2"),
    "Codice": (".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".yaml", ".yml", ".toml", ".rs", ".go", ".java", ".cs", ".html", ".css", ".sql"),
}

_OFFICE_EXTENSIONS = frozenset({".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".pdf", ".txt", ".rtf", ".odt", ".csv"})

_MEDIA_VIRTUAL_KEYS: dict[str, int] = {
    "play_pause": 0xB3,  # VK_MEDIA_PLAY_PAUSE
    "next": 0xB0,  # VK_MEDIA_NEXT_TRACK
    "prev": 0xB1,  # VK_MEDIA_PREV_TRACK
    "stop": 0xB2,  # VK_MEDIA_STOP
    "volume_up": 0xAF,  # VK_VOLUME_UP
    "volume_down": 0xAE,  # VK_VOLUME_DOWN
    "mute": 0xAD,  # VK_VOLUME_MUTE
}

_HOTKEY_MAP: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pgup": 0x21,
    "pgdn": 0x22,
}

_PRIVATE_HOST_RE = re.compile(
    r"^(?:localhost|127\.\d+\.\d+\.\d+|0\.0\.0\.0|\[::1\]|10\.\d+\.\d+\.\d+|"
    r"192\.168\.\d+\.\d+|169\.254\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)$",
    re.IGNORECASE,
)


def _validate_https_url(raw_url: str) -> str:
    url = raw_url.strip()
    if not url or len(url) > 2048:
        raise ToolExecutionError("URL non valido o troppo lungo.", code="invalid_url")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ToolExecutionError("Sono consentiti solo URL pubblici con schema HTTPS.", code="unsafe_url_scheme")
    host = parsed.hostname.lower()
    if _PRIVATE_HOST_RE.match(host) or host.endswith(".local") or host.endswith(".internal"):
        raise ToolExecutionError("Accesso bloccato verso indirizzi locali o privati.", code="unsafe_url_host")
    return url


def _sanitize_search_term(raw: str) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", raw).strip()
    return cleaned[:160]


def _require_allowed_path(path_guard: PathGuard, raw_path: str, *, mode: str = "read") -> Path:
    resolved_candidate = resolve_path_or_alias(raw_path, path_guard)
    res = path_guard.validate(resolved_candidate, mode=mode)  # type: ignore[arg-type]
    if not res.allowed or not res.canonical_path:
        raise ToolExecutionError(
            friendly_path_error(res.violation_code, raw_path, fallback=res.reason),
            code=res.violation_code or "path_denied",
        )
    return Path(res.canonical_path)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


class ScreenUnderstandingTool(ToolAdapter):
    """Lettura locale dello schermo e della finestra attiva (zero upload cloud)."""

    def __init__(self, *, perception_engine: Any | None = None, vision_service: Any | None = None) -> None:
        self._perception = perception_engine
        self._vision = vision_service
        self._spec = ToolSpec(
            name="os.screen_read",
            title="Comprensione schermo",
            description="Acquisisce finestra attiva, UI Automation, screenshot reale locale, OCR e analisi visiva multimodale (se un modello vision locale è installato).",
            category="os",
            read_only=True,
            idempotent=True,
            platform="windows",
            parameters_schema={
                "type": "object",
                "properties": {
                    "include_ocr": {"type": "boolean"},
                    "include_image": {"type": "boolean"},
                    "describe_query": {"type": "string"},
                    "monitor_index": {"type": "integer", "minimum": 1},
                },
            },
        )

    def attach_vision_service(self, vision_service: Any | None) -> None:
        self._vision = vision_service

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def availability(self) -> ToolAvailability:
        if sys.platform != "win32":
            return ToolAvailability(
                available=False,
                reason="Lettura schermo nativa disponibile solo su Windows 11.",
                platform="windows",
            )
        return ToolAvailability(
            available=True,
            reason="Finestra attiva e cattura schermo disponibili localmente; OCR e vision multimodale opzionali.",
            platform="windows",
        )

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status="unavailable",
                summary="Comprensione schermo disponibile solo su Windows 11.",
                error="Eseguire su Windows 11 per leggere lo schermo locale.",
                error_code="windows_only",
            )

        include_ocr = bool(args.get("include_ocr", False))
        include_image = bool(args.get("include_image", False))
        describe_query = str(args.get("describe_query") or "").strip()
        monitor_index = max(1, int(args.get("monitor_index") or 1))
        need_frame = include_ocr or include_image or bool(describe_query)

        def _run() -> dict[str, Any]:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            hwnd = user32.GetForegroundWindow()
            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, buf, 512)
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            screen_w = int(user32.GetSystemMetrics(0))
            screen_h = int(user32.GetSystemMetrics(1))
            data: dict[str, Any] = {
                "active_window": {
                    "hwnd": int(hwnd),
                    "title": buf.value.strip(),
                    "bounds": {
                        "left": int(rect.left),
                        "top": int(rect.top),
                        "right": int(rect.right),
                        "bottom": int(rect.bottom),
                        "width": max(0, int(rect.right - rect.left)),
                        "height": max(0, int(rect.bottom - rect.top)),
                    },
                },
                "screen": {"width": screen_w, "height": screen_h},
                "ocr_available": False,
                "ocr_engine": "none",
                "ocr_text": None,
                "vision_available": False,
                "vision_description": None,
                "local_only": True,
            }

            if include_ocr:
                ocr_done = False
                try:
                    import mss  # type: ignore[import-not-found]
                    import pytesseract  # type: ignore[import-not-found]
                    from PIL import Image  # type: ignore[import-not-found]

                    with mss.mss() as sct:
                        idx = monitor_index if 1 <= monitor_index < len(sct.monitors) else (1 if len(sct.monitors) > 1 else 0)
                        shot = sct.grab(sct.monitors[idx])
                        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                    text = str(pytesseract.image_to_string(img, lang="ita+eng") or "").strip()
                    data["ocr_available"] = True
                    data["ocr_engine"] = "tesseract"
                    data["ocr_text"] = redact_secrets(text)[:4000]
                    ocr_done = True
                except Exception as tess_exc:
                    tess_err = tess_exc.__class__.__name__
                    # Fallback locale nativo Windows 11 (Windows.Media.Ocr, zero upload cloud)
                    ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
                    if ps:
                        import tempfile

                        ps_script = (
                            "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
                            "$b = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
                            "$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height; "
                            "$g = [System.Drawing.Graphics]::FromImage($bmp); "
                            "$g.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size); "
                            "$bmp.Save($env:JARVIS_OCR_IMG, [System.Drawing.Imaging.ImageFormat]::Png); "
                            "$g.Dispose(); $bmp.Dispose(); "
                            "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
                            "$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]; "
                            "$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics,ContentType=WindowsRuntime]; "
                            "$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]; "
                            "function Await($op, $t) { "
                            "$m = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 } | Select-Object -First 1; "
                            "$task = $m.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(); return $task.Result }; "
                            "$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:JARVIS_OCR_IMG)) ([Windows.Storage.StorageFile]); "
                            "$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream]); "
                            "$dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder]); "
                            "$sb = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap]); "
                            "$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages(); "
                            "if ($null -eq $eng) { $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage((New-Object Windows.Globalization.Language('en-US'))) }; "
                            "if ($null -ne $eng) { $res = Await ($eng.RecognizeAsync($sb)) ([Windows.Media.Ocr.OcrResult]); [Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Write-Output $res.Text }; "
                            "$stream.Dispose()"
                        )
                        try:
                            with tempfile.TemporaryDirectory(prefix="jarvis_ocr_") as tmpdir:
                                img_path = os.path.join(tmpdir, "screen.png")
                                env = {**os.environ, "JARVIS_OCR_IMG": img_path}
                                res = run_powershell_utf8(ps, ps_script, env=env, timeout=12)
                                if res.returncode == 0:
                                    text = (res.stdout or "").strip()
                                    data["ocr_available"] = True
                                    data["ocr_engine"] = "windows_ocr"
                                    data["ocr_text"] = redact_secrets(text)[:4000]
                                    ocr_done = True
                                else:
                                    data["ocr_reason"] = (
                                        f"OCR locale non disponibile (tesseract: {tess_err}; "
                                        f"windows_ocr: {(res.stderr or 'errore').strip()[:160]})."
                                    )
                        except Exception as win_exc:
                            data["ocr_reason"] = (
                                f"OCR locale non disponibile (tesseract: {tess_err}; windows_ocr: {win_exc.__class__.__name__})."
                            )
                    if not ocr_done and "ocr_reason" not in data:
                        data["ocr_reason"] = f"OCR locale non disponibile ({tess_err}). Installa mss, pillow e pytesseract."
            return data

        data = await asyncio.to_thread(_run)
        title = data["active_window"]["title"] or "(senza titolo)"

        # Acquisizione frame reale coordinata e mantenuta viva fino al termine dell'analisi vision.
        captured_frame = None
        if need_frame and self._perception is not None and hasattr(self._perception, "capture_frame"):
            cap = await self._perception.capture_frame(monitor_index=monitor_index)
            if cap.get("ok") and cap.get("frame") is not None:
                captured_frame = cap["frame"]
                data["frame"] = cap.get("frame_meta")
                data["visual_change"] = cap.get("change")
                if include_image:
                    data["frame_id"] = captured_frame.frame_id
            else:
                data["frame_error"] = str(cap.get("reason") or "frame_unavailable")

        # Analisi visiva reale tramite modello vision multimodale locale (mai finta).
        if describe_query and captured_frame is not None and self._vision is not None:
            try:
                vis = await self._vision.describe_frame(
                    captured_frame,
                    question=describe_query,
                    ocr_hint=data.get("ocr_text"),
                    window_title=title,
                )
                data["vision_status"] = vis.get("status")
                if vis.get("ok"):
                    data["vision_available"] = True
                    data["vision_model"] = vis.get("model")
                    data["vision_description"] = str(vis.get("description") or "")[:4000]
                else:
                    data["vision_reason"] = str(vis.get("error") or "vision_unavailable")
            finally:
                # Rilascia esplicitamente il frame se il chiamante non ne ha chiesto l'ID per riuso.
                if not include_image and self._perception is not None:
                    self._perception.release_frame(captured_frame.frame_id)
        elif describe_query and captured_frame is None:
            data["vision_status"] = "frame_unavailable"
            data["vision_reason"] = data.get("frame_error") or "Impossibile catturare lo screenshot locale."
        elif describe_query and self._vision is None:
            data["vision_status"] = "vision_service_missing"
            data["vision_reason"] = "Servizio vision locale non inizializzato."

        ocr_ok = bool(data.get("ocr_available"))
        vis_ok = bool(data.get("vision_available"))
        req_ocr = bool(include_ocr)
        req_vis = bool(describe_query)
        summary_parts = [f"Finestra attiva: {title}"]
        if ocr_ok:
            summary_parts.append(f"OCR {data['ocr_engine']}")
        elif req_ocr:
            summary_parts.append("OCR non disponibile")
        if vis_ok:
            summary_parts.append(f"Vision {data.get('vision_model')}")
        elif req_vis:
            summary_parts.append("Vision non disponibile")

        if (req_ocr or req_vis) and not ocr_ok and not vis_ok:
            err_msg = str(data.get("vision_reason") or data.get("ocr_reason") or "OCR e Vision locale non disponibili.")
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status="unavailable",
                summary=" · ".join(summary_parts),
                error=err_msg[:300],
                data=data,
            )
        if req_ocr and req_vis and (ocr_ok ^ vis_ok):
            return ToolResult(
                ok=True,
                tool_name=self.spec.name,
                status="partially_completed",
                summary=" · ".join(summary_parts),
                data=data,
            )
        return ToolResult(
            ok=True,
            tool_name=self.spec.name,
            status="succeeded",
            summary=" · ".join(summary_parts),
            data=data,
        )


class InputControlTool(ToolAdapter):
    """Controllo mouse e tastiera su Windows 11 (SEMPRE HIGH, abortabile dal Kill Switch con rilascio input)."""

    _INPUT_ACTIONS = frozenset(
        {
            "move",
            "click",
            "double_click",
            "right_click",
            "mouse_down",
            "mouse_up",
            "scroll",
            "drag",
            "type_text",
            "hotkey",
            "select_all",
            "copy",
            "paste",
        }
    )

    def __init__(self, kill_switch: KillSwitchController, perception_engine: Any | None = None) -> None:
        import threading

        self._ks = kill_switch
        self._perception = perception_engine
        self._state_lock = threading.RLock()
        self._held_mouse_buttons: set[str] = set()
        self._held_keys: set[int] = set()
        self._ks.register_hook("input_control_release", lambda _reason: self.release_all_inputs())
        self._spec = ToolSpec(
            name="os.input_control",
            title="Controllo mouse e tastiera",
            description="Esegue move, clic, mouse_down/up, scroll, drag, digitazione, scorciatoie e selezione/copia/incolla su Windows 11 (sempre HIGH, con rilascio tasti su Kill Switch, validazione virtual-screen e guardia contesto obsoleto).",
            category="os",
            read_only=False,
            idempotent=False,
            platform="windows",
            parameters_schema={
                "type": "object",
                "required": ["action"],
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": sorted(self._INPUT_ACTIONS),
                    },
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "to_x": {"type": "integer"},
                    "to_y": {"type": "integer"},
                    "button": {"type": "string", "enum": ["left", "right"]},
                    "delta": {"type": "integer"},
                    "text": {"type": "string"},
                    "keys": {"type": "array", "items": {"type": "string"}},
                    "expected_window": {"type": "string"},
                    "expected_snapshot_hash": {"type": "string"},
                },
            },
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def _track_held_mouse(self, button: str, down: bool) -> None:
        with self._state_lock:
            if down:
                self._held_mouse_buttons.add(button)
            else:
                self._held_mouse_buttons.discard(button)

    def _track_held_key(self, vk: int, down: bool) -> None:
        with self._state_lock:
            if down:
                self._held_keys.add(int(vk))
            else:
                self._held_keys.discard(int(vk))

    def held_state(self) -> dict[str, Any]:
        """Espone eventuali tasti o pulsanti ancora tracciati come premuti."""
        with self._state_lock:
            return {
                "mouse_buttons": sorted(self._held_mouse_buttons),
                "keys": sorted(self._held_keys),
            }

    def release_all_inputs(self) -> dict[str, Any]:
        """Rilascia pulsanti mouse e tasti tracciati/modificatori su arresto, errore o Kill Switch."""
        with self._state_lock:
            buttons_to_release = list(self._held_mouse_buttons)
            keys_to_release = list(self._held_keys)
            self._held_mouse_buttons.clear()
            self._held_keys.clear()

        if sys.platform != "win32":
            return {
                "released": False,
                "reason": "windows_only",
                "cleared_tracked_buttons": buttons_to_release,
                "cleared_tracked_keys": keys_to_release,
            }
        try:
            import ctypes

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            MOUSEEVENTF_LEFTUP = 0x0004
            MOUSEEVENTF_RIGHTUP = 0x0010
            KEYEVENTF_KEYUP = 0x0002
            user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            user32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
            for vk in set(keys_to_release) | {0x11, 0x12, 0x10, 0x5B}:  # tracciati + Ctrl/Alt/Shift/Win
                user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
            return {
                "released": True,
                "released_buttons": buttons_to_release,
                "released_keys": keys_to_release,
            }
        except Exception as exc:
            return {"released": False, "reason": str(exc)[:120]}

    def availability(self) -> ToolAvailability:
        if sys.platform != "win32":
            return ToolAvailability(
                available=False,
                reason="Controllo mouse/tastiera disponibile solo su Windows 11.",
                platform="windows",
            )
        return ToolAvailability(available=True, reason="Disponibile tramite Win32 user32/keybd_event (HIGH).", platform="windows")

    def validate_args(self, args: Mapping[str, Any]) -> None:
        action = str(args.get("action") or "").strip().lower()
        if action not in self._INPUT_ACTIONS:
            raise ToolExecutionError(f"Azione input non valida: {action}.", code="invalid_action")
        if action in {"move", "click", "double_click", "right_click"}:
            if args.get("x") is None or args.get("y") is None:
                raise ToolExecutionError(f"Parametri 'x' e 'y' obbligatori per '{action}'.", code="missing_coords")
        elif action in {"mouse_down", "mouse_up"}:
            btn = str(args.get("button") or "left").strip().lower()
            if btn not in {"left", "right"}:
                raise ToolExecutionError("Parametro 'button' deve essere 'left' o 'right'.", code="invalid_button")
        elif action == "drag":
            if any(args.get(k) is None for k in ("x", "y", "to_x", "to_y")):
                raise ToolExecutionError("Parametri 'x', 'y', 'to_x', 'to_y' obbligatori per drag.", code="missing_coords")
        elif action == "type_text":
            text = str(args.get("text") or "")
            if not text or len(text) > 500:
                raise ToolExecutionError("Parametro 'text' obbligatorio (max 500 caratteri).", code="invalid_text")
        elif action == "hotkey":
            keys = args.get("keys")
            if not isinstance(keys, list) or not (1 <= len(keys) <= 4):
                raise ToolExecutionError("Parametro 'keys' deve contenere tra 1 e 4 tasti.", code="invalid_hotkey")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        if self._ks.is_active:
            self.release_all_inputs()
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status="kill_switch_active",
                summary="Azione input interrotta dal Kill Switch globale.",
                error="Kill Switch attivo.",
                error_code="kill_switch_active",
            )
        if sys.platform != "win32":
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status="unavailable",
                summary="Controllo mouse/tastiera disponibile solo su Windows 11.",
                error="Eseguire su Windows 11 per usare os.input_control.",
                error_code="windows_only",
            )

        action = str(args["action"]).strip().lower()
        expected_window = str(args.get("expected_window") or "").strip() or None
        expected_hash = str(args.get("expected_snapshot_hash") or "").strip() or None

        def _validate_virtual_point(user32: Any, x: int, y: int) -> None:
            # SM_XVIRTUALSCREEN=76, SM_YVIRTUALSCREEN=77, SM_CXVIRTUALSCREEN=78, SM_CYVIRTUALSCREEN=79
            vx = int(user32.GetSystemMetrics(76))
            vy = int(user32.GetSystemMetrics(77))
            vw = int(user32.GetSystemMetrics(78)) or int(user32.GetSystemMetrics(0))
            vh = int(user32.GetSystemMetrics(79)) or int(user32.GetSystemMetrics(1))
            if not (vx <= x < vx + vw and vy <= y < vy + vh):
                raise ToolExecutionError(
                    f"Coordinate ({x}, {y}) fuori dallo schermo virtuale [{vx}..{vx + vw}, {vy}..{vy + vh}].",
                    code="coords_out_of_bounds",
                )

        def _run() -> dict[str, Any]:
            import ctypes
            import time

            enable_dpi_awareness()
            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            MOUSEEVENTF_LEFTDOWN = 0x0002
            MOUSEEVENTF_LEFTUP = 0x0004
            MOUSEEVENTF_RIGHTDOWN = 0x0008
            MOUSEEVENTF_RIGHTUP = 0x0010
            MOUSEEVENTF_WHEEL = 0x0800
            KEYEVENTF_KEYUP = 0x0002

            # Verifica anti-stale prima di qualsiasi azione mouse/tastiera.
            if expected_window or expected_hash:
                hwnd = user32.GetForegroundWindow()
                buf = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, buf, 512)
                curr_title = buf.value.strip()
                latest_snap = getattr(self._perception, "latest", None) if self._perception is not None else None
                curr_hash = getattr(latest_snap, "content_hash", None)
                if self._perception is not None and hasattr(self._perception, "guard"):
                    ok_ctx, reason = self._perception.guard.check(
                        current_window_title=curr_title,
                        current_snapshot_hash=curr_hash,
                        expected_window=expected_window,
                        expected_snapshot_hash=expected_hash,
                    )
                    if not ok_ctx:
                        raise ToolExecutionError(reason, code="stale_context")
                elif expected_window and expected_window.lower() not in curr_title.lower():
                    raise ToolExecutionError(
                        f"Finestra attiva cambiata: attesa '{expected_window}', trovata '{curr_title or '(nessuna)'}'.",
                        code="stale_context",
                    )

            pressed_vks: list[int] = []
            try:
                if action == "move":
                    x, y = int(args["x"]), int(args["y"])
                    _validate_virtual_point(user32, x, y)
                    if not user32.SetCursorPos(x, y):
                        raise ToolExecutionError(f"SetCursorPos fallito verso ({x}, {y}).", code="cursor_move_failed")
                    return {"action": action, "x": x, "y": y, "verified": True}

                if action in {"mouse_down", "mouse_up"}:
                    btn = str(args.get("button") or "left").strip().lower()
                    if args.get("x") is not None and args.get("y") is not None:
                        x, y = int(args["x"]), int(args["y"])
                        _validate_virtual_point(user32, x, y)
                        if not user32.SetCursorPos(x, y):
                            raise ToolExecutionError(f"SetCursorPos fallito verso ({x}, {y}).", code="cursor_move_failed")
                    if action == "mouse_down":
                        ev = MOUSEEVENTF_RIGHTDOWN if btn == "right" else MOUSEEVENTF_LEFTDOWN
                        self._track_held_mouse(btn, True)
                        user32.mouse_event(ev, 0, 0, 0, 0)
                    else:
                        ev = MOUSEEVENTF_RIGHTUP if btn == "right" else MOUSEEVENTF_LEFTUP
                        user32.mouse_event(ev, 0, 0, 0, 0)
                        self._track_held_mouse(btn, False)
                    return {"action": action, "button": btn}

                if action in {"click", "double_click", "right_click"}:
                    x, y = int(args["x"]), int(args["y"])
                    _validate_virtual_point(user32, x, y)
                    if self._perception is not None and hasattr(self._perception, "guard"):
                        latest_snap = getattr(self._perception, "latest", None)
                        ok_click, click_reason = self._perception.guard.record_click(
                            str(getattr(latest_snap, "content_hash", "") or ""), x, y
                        )
                        if not ok_click:
                            raise ToolExecutionError(click_reason, code="repeated_stale_click")
                    if not user32.SetCursorPos(x, y):
                        raise ToolExecutionError(f"SetCursorPos fallito verso ({x}, {y}).", code="cursor_move_failed")
                    if action == "right_click":
                        self._track_held_mouse("right", True)
                        try:
                            user32.mouse_event(MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
                        finally:
                            user32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
                            self._track_held_mouse("right", False)
                    else:
                        clicks = 2 if action == "double_click" else 1
                        for _ in range(clicks):
                            self._track_held_mouse("left", True)
                            try:
                                user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                            finally:
                                user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                                self._track_held_mouse("left", False)
                            if clicks == 2:
                                time.sleep(0.06)
                    return {"action": action, "x": x, "y": y}

                if action == "scroll":
                    delta = max(-2400, min(2400, int(args.get("delta") or -120)))
                    user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
                    return {"action": action, "delta": delta}

                if action == "drag":
                    x, y, tx, ty = int(args["x"]), int(args["y"]), int(args["to_x"]), int(args["to_y"])
                    _validate_virtual_point(user32, x, y)
                    _validate_virtual_point(user32, tx, ty)
                    user32.SetCursorPos(x, y)
                    self._track_held_mouse("left", True)
                    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                    try:
                        steps = 12
                        for i in range(1, steps + 1):
                            if self._ks.is_active:
                                raise ToolExecutionError("Drag interrotto dal Kill Switch.", code="kill_switch_active")
                            nx = int(x + (tx - x) * (i / steps))
                            ny = int(y + (ty - y) * (i / steps))
                            user32.SetCursorPos(nx, ny)
                            time.sleep(0.015)
                    finally:
                        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                        self._track_held_mouse("left", False)
                    return {"action": action, "from": [x, y], "to": [tx, ty]}

                if action in {"hotkey", "select_all", "copy", "paste"}:
                    if action == "select_all":
                        keys_list = ["ctrl", "a"]
                    elif action == "copy":
                        keys_list = ["ctrl", "c"]
                    elif action == "paste":
                        keys_list = ["ctrl", "v"]
                    else:
                        keys_list = [str(k) for k in args["keys"]]
                    vks: list[int] = []
                    for raw_key in keys_list:
                        k = str(raw_key).strip().lower()
                        if k in _HOTKEY_MAP:
                            vks.append(_HOTKEY_MAP[k])
                        elif len(k) == 1 and k.isascii() and k.isalnum():
                            vks.append(ord(k.upper()))
                        else:
                            raise ToolExecutionError(f"Tasto non supportato: {raw_key}", code="unsupported_key")
                    for vk in vks:
                        self._track_held_key(vk, True)
                        user32.keybd_event(vk, 0, 0, 0)
                        pressed_vks.append(vk)
                    return {"action": action, "keys": keys_list}

                # type_text via SendInput Unicode con struct INPUT completa x64 (40 byte con MOUSEINPUT).
                text = str(args["text"])
                INPUT_KEYBOARD = 1
                KEYEVENTF_UNICODE = 0x0004
                _MOUSEINPUT, _KEYBDINPUT, _HARDWAREINPUT, _INPUT_UNION, _INPUT = build_win32_input_types(ctypes)
                sent_events = 0

                for ch in text:
                    if self._ks.is_active:
                        raise ToolExecutionError("Digitazione interrotta dal Kill Switch.", code="kill_switch_active")
                    code = ord(ch)
                    down = _INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, None)))
                    up = _INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, None)))
                    if user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(_INPUT)) != 1:
                        raise ToolExecutionError(
                            "SendInput rifiutato da Windows (possibile finestra elevata/UIPI o sessione bloccata).",
                            code="send_input_rejected",
                        )
                    sent_events += 1
                    if user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(_INPUT)) != 1:
                        raise ToolExecutionError(
                            "SendInput (key up) rifiutato da Windows.",
                            code="send_input_rejected",
                        )
                    sent_events += 1
                return {
                    "action": action,
                    "length": len(text),
                    "events_sent": sent_events,
                    "input_struct_size": ctypes.sizeof(_INPUT),
                    "verified": sent_events == len(text) * 2,
                }
            finally:
                for vk in reversed(pressed_vks):
                    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
                    self._track_held_key(vk, False)

        try:
            data = await asyncio.to_thread(_run)
        except ToolExecutionError as exc:
            if exc.code in {"stale_context", "repeated_stale_click"}:
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status="stale_context",
                    summary=exc.message,
                    error=exc.message,
                    error_code=exc.code,
                )
            if exc.code == "kill_switch_active":
                self.release_all_inputs()
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status="kill_switch_active",
                    summary=exc.message,
                    error=exc.message,
                    error_code=exc.code,
                )
            raise
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Input '{action}' eseguito", data=data)


class ClipboardTool(ToolAdapter):
    """Lettura/scrittura protetta degli appunti con redazione automatica dei segreti (HIGH)."""

    def __init__(self) -> None:
        self._spec = ToolSpec(
            name="os.clipboard",
            title="Appunti di sistema",
            description="Legge o scrive testo negli appunti di Windows con redazione automatica di segreti e token (sempre HIGH).",
            category="os",
            read_only=False,
            idempotent=False,
            platform="windows",
            parameters_schema={
                "type": "object",
                "required": ["action"],
                "properties": {
                    "action": {"type": "string", "enum": ["read", "write"]},
                    "text": {"type": "string"},
                },
            },
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def availability(self) -> ToolAvailability:
        if sys.platform != "win32":
            return ToolAvailability(
                available=False,
                reason="Accesso appunti nativo disponibile solo su Windows 11.",
                platform="windows",
            )
        return ToolAvailability(available=True, reason="Disponibile tramite Win32/PowerShell non-admin (HIGH).", platform="windows")

    def validate_args(self, args: Mapping[str, Any]) -> None:
        action = str(args.get("action") or "").strip().lower()
        if action not in {"read", "write"}:
            raise ToolExecutionError("Azione appunti non valida. Usa: read o write.", code="invalid_action")
        if action == "write":
            text = str(args.get("text") or "")
            if len(text) > 8000:
                raise ToolExecutionError("Testo troppo lungo per gli appunti (max 8000 caratteri).", code="text_too_large")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status="unavailable",
                summary="Accesso agli appunti disponibile solo su Windows 11.",
                error="Eseguire su Windows 11 per usare os.clipboard.",
                error_code="windows_only",
            )

        action = str(args["action"]).strip().lower()

        def _run() -> dict[str, Any]:
            ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
            if not ps:
                raise ToolExecutionError("PowerShell non disponibile per gestire gli appunti.", code="powershell_missing")
            if action == "read":
                res = run_powershell_utf8(ps, "Get-Clipboard -Raw", timeout=4)
                raw = (res.stdout or "")[:8000]
                redacted = redact_secrets(raw)
                return {
                    "action": "read",
                    "text": redacted,
                    "length": len(raw),
                    "secrets_redacted": redacted != raw,
                }
            # Scrittura sicura tramite variabile d'ambiente: nessun escaping shell.
            env = {**os.environ, "JARVIS_CLIP_TEXT": str(args.get("text") or "")}
            res = run_powershell_utf8(ps, "Set-Clipboard -Value $env:JARVIS_CLIP_TEXT", env=env, timeout=4)
            if res.returncode != 0:
                raise ToolExecutionError(res.stderr.strip() or "Impossibile scrivere negli appunti.", code="clipboard_write_failed")
            return {"action": "write", "length": len(str(args.get("text") or ""))}

        data = await asyncio.to_thread(_run)
        summary = (
            f"Appunti letti ({data['length']} caratteri"
            + (", segreti oscurati" if data.get("secrets_redacted") else "")
            + ")"
            if action == "read"
            else f"Testo copiato negli appunti ({data['length']} caratteri)"
        )
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=summary, data=data)


_MEDIA_ALL_ACTIONS = (*_MEDIA_VIRTUAL_KEYS.keys(), "set_volume")


class MediaControlTool(ToolAdapter):
    """Controllo multimediale e volume esatto Windows (LOW)."""

    def __init__(self) -> None:
        self._spec = ToolSpec(
            name="os.media_control",
            title="Controllo media e volume",
            description="Gestisce riproduzione multimediale e volume su Windows 11 (play/pausa, successivo, precedente, volume +/-, muto, set_volume 0-100%).",
            category="os",
            read_only=False,
            idempotent=False,
            platform="windows",
            parameters_schema={
                "type": "object",
                "required": ["action"],
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(_MEDIA_ALL_ACTIONS),
                    },
                    "steps": {"type": "integer"},
                    "level": {"type": "integer", "minimum": 0, "maximum": 100},
                },
            },
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def availability(self) -> ToolAvailability:
        if sys.platform != "win32":
            return ToolAvailability(
                available=False,
                reason="Controllo media/volume Windows disponibile solo su Windows 11.",
                platform="windows",
            )
        return ToolAvailability(
            available=True,
            reason="Disponibile tramite tasti virtuali media Windows e Core Audio (pycaw/COM non-admin per set_volume).",
            platform="windows",
        )

    def validate_args(self, args: Mapping[str, Any]) -> None:
        action = str(args.get("action") or "").strip().lower()
        if action not in _MEDIA_ALL_ACTIONS:
            raise ToolExecutionError(f"Azione media non valida: {action}.", code="invalid_action")
        if action == "set_volume":
            level = args.get("level")
            if isinstance(level, bool) or not isinstance(level, int) or not (0 <= level <= 100):
                raise ToolExecutionError("Parametro 'level' obbligatorio (intero 0-100) per set_volume.", code="invalid_volume_level")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status="unavailable",
                summary="Controllo multimediale disponibile solo su Windows 11.",
                error="Eseguire su Windows 11 per usare os.media_control.",
                error_code="windows_only",
            )

        action = str(args["action"]).strip().lower()

        if action == "set_volume":
            level = int(args["level"])
            scalar = max(0.0, min(1.0, level / 100.0))

            def _set_exact_volume() -> dict[str, Any]:
                # Strategia 1: pycaw (Core Audio diretto)
                try:
                    from ctypes import POINTER, cast  # noqa: F401
                    from comtypes import CLSCTX_ALL  # type: ignore[import-not-found]
                    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore[import-not-found]

                    devices = AudioUtilities.GetSpeakers()
                    interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                    endpoint = cast(interface, POINTER(IAudioEndpointVolume))
                    endpoint.SetMasterVolumeLevelScalar(scalar, None)
                    return {"ok": True, "action": "set_volume", "level": level, "method": "pycaw"}
                except Exception as pycaw_exc:
                    pycaw_err = pycaw_exc.__class__.__name__

                # Strategia 2: PowerShell non-admin con COM IAudioEndpointVolume via $env:JARVIS_VOL_LEVEL
                ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
                if ps:
                    ps_code = (
                        "$cs = @'\n"
                        "using System; using System.Runtime.InteropServices;\n"
                        "[Guid(\"5CDF2C82-841E-4546-9722-0CF74078229A\"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]\n"
                        "interface IAudioEndpointVolume { int _0(); int _1(); int _2(); int _3(); int SetMasterVolumeLevelScalar(float fLevel, Guid pguidEventContext); int _5(); int GetMasterVolumeLevelScalar(out float pfLevel); }\n"
                        "[Guid(\"D666063F-1587-4E43-81F1-B948E807363F\"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]\n"
                        "interface IMMDevice { int Activate(ref Guid id, int clsCtx, IntPtr activationParams, out IAudioEndpointVolume aev); }\n"
                        "[Guid(\"A95664D2-9614-4F35-A746-DE8DB63617E6\"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]\n"
                        "interface IMMDeviceEnumerator { int _0(); int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice endpoint); }\n"
                        "[ComImport, Guid(\"BCDE0395-E52F-467C-8E3D-C4579291692E\")] class MMDeviceEnumeratorComObject {}\n"
                        "public static class JarvisVol { public static void Set(float level) {\n"
                        "  var en = (IMMDeviceEnumerator)(new MMDeviceEnumeratorComObject());\n"
                        "  IMMDevice dev; en.GetDefaultAudioEndpoint(0, 1, out dev);\n"
                        "  var iid = typeof(IAudioEndpointVolume).GUID; IAudioEndpointVolume vol;\n"
                        "  dev.Activate(ref iid, 23, IntPtr.Zero, out vol); vol.SetMasterVolumeLevelScalar(level, Guid.Empty);\n"
                        "}}\n"
                        "'@; Add-Type -TypeDefinition $cs -ErrorAction Stop; "
                        "$lvl = [double]$env:JARVIS_VOL_LEVEL / 100.0; "
                        "if ($lvl -lt 0) { $lvl = 0 }; if ($lvl -gt 1) { $lvl = 1 }; "
                        "[JarvisVol]::Set([float]$lvl)"
                    )
                    env = {**os.environ, "JARVIS_VOL_LEVEL": str(level)}
                    res = run_powershell_utf8(ps, ps_code, env=env, timeout=8)
                    if res.returncode == 0:
                        return {"ok": True, "action": "set_volume", "level": level, "method": "powershell_core_audio"}
                    return {
                        "ok": False,
                        "error": f"Impossibile impostare volume al {level}% (pycaw: {pycaw_err}; PowerShell COM: {(res.stderr or 'errore').strip()[:160]}).",
                    }
                return {
                    "ok": False,
                    "error": f"Impossibile impostare volume al {level}%: né pycaw né PowerShell disponibili ({pycaw_err}).",
                }

            res_vol = await asyncio.to_thread(_set_exact_volume)
            if not res_vol.get("ok"):
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status="unavailable",
                    summary=str(res_vol.get("error") or f"Volume al {level}% non impostato."),
                    error=str(res_vol.get("error") or "volume_set_unavailable"),
                    error_code="volume_set_unavailable",
                )
            return ToolResult(
                ok=True,
                tool_name=self.spec.name,
                status="succeeded",
                summary=f"Volume di sistema impostato al {level}% ({res_vol['method']})",
                data=res_vol,
            )

        vk = _MEDIA_VIRTUAL_KEYS[action]
        steps = max(1, min(15, int(args.get("steps") or (3 if action in {"volume_up", "volume_down"} else 1))))

        def _run() -> None:
            import ctypes

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            KEYEVENTF_KEYUP = 0x0002
            for _ in range(steps):
                user32.keybd_event(vk, 0, 0, 0)
                user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)

        await asyncio.to_thread(_run)
        return ToolResult(
            ok=True,
            tool_name=self.spec.name,
            status="succeeded",
            summary=f"Comando media '{action}' inviato" + (f" ({steps} step)" if steps > 1 else ""),
            data={"action": action, "steps": steps},
        )


_EXPLORER_FOLDER_ALIASES: dict[str, tuple[str, ...]] = {
    "download": ("Downloads",),
    "downloads": ("Downloads",),
    "scaricati": ("Downloads",),
    "desktop": ("Desktop", os.path.join("OneDrive", "Desktop")),
    "documenti": ("Documents", "Documenti", os.path.join("OneDrive", "Documents")),
    "documents": ("Documents", "Documenti", os.path.join("OneDrive", "Documents")),
    "immagini": ("Pictures", "Immagini", os.path.join("OneDrive", "Pictures")),
    "pictures": ("Pictures", "Immagini", os.path.join("OneDrive", "Pictures")),
    "musica": ("Music", "Musica"),
    "music": ("Music", "Musica"),
    "video": ("Videos", "Video"),
    "videos": ("Videos", "Video"),
}


def _resolve_explorer_folder(raw_path: str, path_guard: PathGuard) -> Path:
    cleaned = raw_path.strip()
    if not cleaned:
        raise ToolExecutionError("Parametro 'path' obbligatorio per open_folder.", code="missing_path")
    known = resolve_known_folder(cleaned, must_exist=False)
    candidate = str(known) if known is not None else cleaned
    # Anche le cartelle note (Download/Desktop/Documenti/...) devono rispettare PathGuard.
    return _require_allowed_path(path_guard, candidate, mode="list")


_SPOTIFY_ACTIONS = frozenset({"open", "search", "play", "pause", "resume", "next", "prev", "now_playing"})


class AppActionTool(ToolAdapter):
    """Azioni contestuali sicure su app comuni (Spotify verificabile, Chrome/Edge, Discord, Office, Explorer)."""

    def __init__(
        self,
        path_guard: PathGuard,
        kill_switch: KillSwitchController,
        launcher: WindowsAppLauncher | None = None,
        spotify_controller: SpotifyController | None = None,
        app_adapters: ApplicationAdapterRegistry | None = None,
    ) -> None:
        self._path_guard = path_guard
        self._ks = kill_switch
        self._launcher = launcher or WindowsAppLauncher()
        self._spotify = spotify_controller or SpotifyController(launcher=self._launcher, kill_switch=self._ks)
        self._app_adapters = app_adapters or build_default_app_adapter_registry()
        self._spec = ToolSpec(
            name="os.app_action",
            title="Azioni rapide su applicazioni",
            description="Esegue azioni verificate: ricerca/play/pausa/skip/now_playing su Spotify, apertura URL HTTPS o ricerca web su Chrome/Edge, bozza Discord (mai invio automatico), documenti Office autorizzati, apertura cartelle in Esplora file.",
            category="os",
            read_only=False,
            idempotent=False,
            platform="windows",
            parameters_schema={
                "type": "object",
                "required": ["app", "action"],
                "properties": {
                    "app": {"type": "string", "enum": ["spotify", "chrome", "edge", "discord", "office", "explorer"]},
                    "action": {"type": "string"},
                    "query": {"type": "string"},
                    "url": {"type": "string"},
                    "engine": {"type": "string", "enum": ["google", "bing", "duckduckgo"]},
                    "path": {"type": "string"},
                    "draft_text": {"type": "string"},
                },
            },
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def availability(self) -> ToolAvailability:
        if sys.platform != "win32":
            return ToolAvailability(
                available=False,
                reason="Azioni app desktop native disponibili su Windows 11.",
                platform="windows",
            )
        return ToolAvailability(
            available=True,
            reason="Disponibile per Spotify, Chrome/Edge (URL HTTPS e ricerca), Discord (solo bozza), Office (PathGuard) ed Esplora file.",
            platform="windows",
        )

    def validate_args(self, args: Mapping[str, Any]) -> None:
        app = str(args.get("app") or "").strip().lower()
        action = str(args.get("action") or "").strip().lower()
        if app not in {"spotify", "chrome", "edge", "discord", "office", "explorer"}:
            raise ToolExecutionError("Applicazione non supportata per os.app_action.", code="unsupported_app")
        adapter_spec = self._app_adapters.resolve_by_name(app)
        if adapter_spec is not None and adapter_spec.draft_only and action in {"send", "send_message", "post_message"}:
            raise ToolExecutionError(
                f"{adapter_spec.display_name} è configurato in modalità solo bozza: invio automatico bloccato.",
                code="draft_only_blocked",
            )
        if adapter_spec is not None and action not in {"open"} and action not in adapter_spec.supported_actions:
            if not (adapter_spec.app_id == "browser" and action in {"open", "open_url", "search"}):
                raise ToolExecutionError(
                    f"Azione '{action}' non supportata dall'adattatore {adapter_spec.display_name}.",
                    code="invalid_action",
                )
        if app == "spotify" and action not in _SPOTIFY_ACTIONS:
            raise ToolExecutionError(
                "Azioni Spotify valide: open, search, play, pause, resume, next, prev, now_playing.",
                code="invalid_action",
            )
        if app in {"chrome", "edge"} and action not in {"open", "open_url", "search"}:
            raise ToolExecutionError("Azioni browser valide: open, open_url, search.", code="invalid_action")
        if app == "discord" and action not in {"open", "draft_message"}:
            raise ToolExecutionError("Azioni Discord valide: open, draft_message (invio automatico bloccato).", code="invalid_action")
        if app == "office" and action != "open_document":
            raise ToolExecutionError("Azione Office valida: open_document.", code="invalid_action")
        if app == "explorer" and action not in {"open", "open_folder"}:
            raise ToolExecutionError("Azioni Explorer valide: open, open_folder.", code="invalid_action")

        if app in {"chrome", "edge"} and action == "open_url":
            _validate_https_url(str(args.get("url") or ""))
        if app in {"chrome", "edge"} and action == "search" and not _sanitize_search_term(str(args.get("query") or "")):
            raise ToolExecutionError("Parametro 'query' obbligatorio per la ricerca nel browser.", code="missing_query")
        if app == "spotify" and action == "search" and not _sanitize_search_term(str(args.get("query") or "")):
            raise ToolExecutionError("Parametro 'query' obbligatorio per la ricerca su Spotify.", code="missing_query")
        if app == "office":
            raw_path = str(args.get("path") or "").strip()
            if not raw_path:
                raise ToolExecutionError("Parametro 'path' obbligatorio per aprire un documento.", code="missing_path")
            resolved = _require_allowed_path(self._path_guard, raw_path, mode="read")
            if resolved.suffix.lower() not in _OFFICE_EXTENSIONS:
                raise ToolExecutionError("Estensione documento non consentita per open_document.", code="unsupported_extension")
        if app == "explorer" and action == "open_folder":
            _resolve_explorer_folder(str(args.get("path") or ""), self._path_guard)

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        app = str(args["app"]).strip().lower()
        action = str(args["action"]).strip().lower()

        if app == "explorer" and action == "open_folder":
            target = _resolve_explorer_folder(str(args.get("path") or ""), self._path_guard)
            if sys.platform != "win32":
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status="unavailable",
                    summary=f"Cartella '{target}' individuata ma apertura in Esplora file disponibile solo su Windows 11.",
                    error="Eseguire su Windows 11 per aprire Esplora file.",
                    error_code="windows_only",
                    data={"path": str(target)},
                )
            if not target.is_dir():
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status="failed",
                    summary=f"Cartella non trovata sul PC: '{target}'.",
                    error=f"Cartella inesistente: {target}",
                    error_code="folder_not_found",
                    data={"path": str(target)},
                )
            proc = subprocess.Popen(
                ["explorer.exe", str(target)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
            )
            self._ks.register_subprocess(proc)
            return ToolResult(
                ok=True,
                tool_name=self.spec.name,
                status="succeeded",
                summary=f"Aperta cartella '{target.name or target}' in Esplora file",
                data={"app": "explorer", "path": str(target), "pid": proc.pid},
            )

        if app == "spotify" and action in {"search", "play", "pause", "resume", "next", "prev", "now_playing"}:
            if action == "now_playing":
                np_res = await self._spotify.now_playing()
                if np_res.get("ok"):
                    title = str(np_res.get("title") or "brano sconosciuto")
                    artist = str(np_res.get("artist") or "")
                    state_lbl = "in riproduzione" if np_res.get("is_playing") else "in pausa"
                    summary = f"Spotify ({state_lbl}): {title}" + (f" — {artist}" if artist else "")
                    return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=summary, data=np_res)
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status=str(np_res.get("status") or "unavailable"),
                    summary=str(np_res.get("reason") or "Impossibile leggere il brano attivo su Spotify."),
                    error=str(np_res.get("reason") or "spotify_unavailable"),
                    error_code="spotify_unavailable",
                    data=np_res,
                )

            if action in {"pause", "resume", "next", "prev"} or (action == "play" and not _sanitize_search_term(str(args.get("query") or ""))):
                ctrl_res = await self._spotify.control_playback(action)
                if ctrl_res.get("verified"):
                    np = ctrl_res.get("now_playing") or {}
                    track_info = f" ({np.get('title')})" if isinstance(np, dict) and np.get("title") else ""
                    return ToolResult(
                        ok=True,
                        tool_name=self.spec.name,
                        status="succeeded",
                        summary=f"Spotify '{action}' verificato{track_info}.",
                        data=ctrl_res,
                    )
                status_out = "partially_completed" if ctrl_res.get("status") == "partially_completed" else str(ctrl_res.get("status") or "unavailable")
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status=status_out,
                    summary=str(ctrl_res.get("warning") or ctrl_res.get("error") or f"Azione Spotify '{action}' non verificata."),
                    error=str(ctrl_res.get("error") or ctrl_res.get("warning") or "spotify_unverified"),
                    error_code="spotify_unverified",
                    data=ctrl_res,
                )

            term = _sanitize_search_term(str(args.get("query") or ""))
            auto_play = action == "play"
            sp_res = await self._spotify.search_and_play(term, auto_play=auto_play)
            if sp_res.get("verified"):
                np = sp_res.get("now_playing") or sp_res.get("selected") or {}
                title = str(np.get("title") or term) if isinstance(np, dict) else term
                artist = str(np.get("artist") or "") if isinstance(np, dict) else ""
                summary = (
                    f"Riproduzione avviata e verificata su Spotify: {title}" + (f" — {artist}" if artist else "")
                    if auto_play
                    else f"Risultati Spotify verificati per '{term}': {title}"
                )
                return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=summary, data=sp_res)
            status_out = "partially_completed" if sp_res.get("status") == "partially_completed" else str(sp_res.get("status") or "unavailable")
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status=status_out,
                summary=str(sp_res.get("warning") or sp_res.get("error") or f"Spotify non ha confermato '{term}'."),
                error=str(sp_res.get("error") or sp_res.get("warning") or "spotify_unverified"),
                error_code="spotify_unverified",
                data=sp_res,
            )

        if app in {"chrome", "edge"} and action in {"open_url", "search"}:
            if action == "search":
                term = _sanitize_search_term(str(args.get("query") or ""))
                engine = str(args.get("engine") or "google").strip().lower()
                encoded = urllib.parse.quote_plus(term)
                if engine == "bing":
                    raw_url = f"https://www.bing.com/search?q={encoded}"
                elif engine == "duckduckgo":
                    raw_url = f"https://duckduckgo.com/?q={encoded}"
                else:
                    raw_url = f"https://www.google.com/search?q={encoded}"
                safe_url = _validate_https_url(raw_url)
            else:
                term = ""
                engine = "direct"
                safe_url = _validate_https_url(str(args["url"]))

            # 1) Se il browser reale ha una sessione CDP opt-in collegata, esegui e verifica direttamente nella pagina.
            browser_adapter = getattr(self, "_browser_adapter", None)
            if browser_adapter is not None and getattr(browser_adapter, "is_cdp_attached", False):
                if action == "search" and term:
                    cdp_res = await browser_adapter.search_web(term, engine=engine if engine in {"duckduckgo", "google", "bing"} else "duckduckgo")
                else:
                    cdp_res = await browser_adapter.navigate(safe_url)
                if cdp_res.get("ok") and cdp_res.get("verified"):
                    count = int(cdp_res.get("count") or len(cdp_res.get("results") or []))
                    summary = (
                        f"Ricerca '{term}' eseguita e verificata nel browser collegato via CDP ({count} risultati)."
                        if action == "search"
                        else f"URL aperto e verificato nel browser collegato via CDP: {cdp_res.get('title') or safe_url}"
                    )
                    return ToolResult(
                        ok=True,
                        tool_name=self.spec.name,
                        status="succeeded",
                        summary=summary,
                        data={**cdp_res, "browser_mode": "cdp_attached", "url": safe_url, "query": term or None},
                        tainted=True,
                        taint_sources=("web",),
                    )
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status="partially_completed",
                    summary=str(cdp_res.get("error") or f"CDP collegato ma navigazione non verificata per '{term or safe_url}'."),
                    error=str(cdp_res.get("error") or "cdp_unverified"),
                    error_code="cdp_unverified",
                    data={**cdp_res, "browser_mode": "cdp_attached", "url": safe_url, "query": term or None},
                    tainted=True,
                    taint_sources=("web",),
                )

            if sys.platform != "win32":
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status="unavailable",
                    summary="URL HTTPS validato ma apertura browser desktop disponibile solo su Windows 11 (e nessuna sessione CDP collegata).",
                    error="Eseguire su Windows 11 o collegare il browser via CDP opt-in.",
                    error_code="windows_only",
                    data={"url": safe_url, "app": app, "query": term or None, "browser_mode": "none"},
                )
            target_app, _ = await asyncio.to_thread(self._launcher.resolve, app)
            if target_app is not None and target_app.kind == "exe" and os.path.isfile(target_app.target):
                proc = subprocess.Popen([target_app.target, safe_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
                self._ks.register_subprocess(proc)
                await asyncio.sleep(0.25)
                rc = proc.poll()
                if rc is not None and rc != 0:
                    return ToolResult(
                        ok=False,
                        tool_name=self.spec.name,
                        status="failed",
                        summary=f"Avvio di {target_app.name} terminato con codice {rc}.",
                        error=f"process_exited_{rc}",
                        error_code="app_launch_failed",
                        data={"url": safe_url, "query": term or None, "pid": proc.pid, "exit_code": rc, "app": target_app.name},
                    )
                # Focus della finestra esistente o appena aperta (best-effort)
                try:
                    await asyncio.to_thread(self._launcher.focus_or_launch, app, kill_switch=self._ks)
                except Exception:
                    pass
                # Onestà operativa: senza CDP/DOM non possiamo verificare che la pagina o i risultati siano realmente leggibili.
                label_msg = (
                    f"Scheda aperta in {target_app.name} per '{term}' (contenuto pagina non verificabile senza CDP opt-in o ricerca web integrata)."
                    if term
                    else f"Richiesta apertura URL in {target_app.name} (caricamento DOM non verificato senza CDP)."
                )
                return ToolResult(
                    ok=True,
                    tool_name=self.spec.name,
                    status="partially_completed",
                    summary=label_msg,
                    data={
                        "url": safe_url,
                        "query": term or None,
                        "pid": proc.pid,
                        "app": target_app.name,
                        "browser_mode": "external_launch_only",
                        "page_verified": False,
                    },
                )
            os.startfile(safe_url)  # type: ignore[attr-defined]
            label_msg = (
                f"Scheda aperta nel browser predefinito per '{term}' (contenuto non verificato senza CDP o provider web)."
                if term
                else "Richiesta apertura URL nel browser predefinito (caricamento non verificato)."
            )
            return ToolResult(
                ok=True,
                tool_name=self.spec.name,
                status="partially_completed",
                summary=label_msg,
                data={"url": safe_url, "query": term or None, "browser_mode": "external_launch_only", "page_verified": False},
            )

        if app == "discord" and action == "draft_message":
            draft = redact_secrets(str(args.get("draft_text") or "").strip())[:1000]
            if not draft:
                raise ToolExecutionError("Parametro 'draft_text' obbligatorio.", code="missing_draft")
            if sys.platform == "win32":
                await asyncio.to_thread(self._launcher.focus_or_launch, "discord", kill_switch=self._ks)
            return ToolResult(
                ok=True,
                tool_name=self.spec.name,
                status="succeeded",
                summary="Bozza Discord preparata (nessun messaggio inviato automaticamente).",
                data={"app": "discord", "draft_only": True, "auto_sent": False, "draft_text": draft},
            )

        if app == "office" and action == "open_document":
            resolved = _require_allowed_path(self._path_guard, str(args["path"]), mode="read")
            if not resolved.is_file():
                raise ToolExecutionError(f"Documento non trovato: {resolved}", code="file_not_found")
            if sys.platform != "win32":
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status="unavailable",
                    summary="Apertura documenti Office nativa disponibile su Windows 11.",
                    error="Eseguire su Windows 11 per aprire il documento.",
                    error_code="windows_only",
                    data={"path": str(resolved)},
                )
            os.startfile(str(resolved))  # type: ignore[attr-defined]
            return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Aperto documento '{resolved.name}'", data={"path": str(resolved)})

        # Azione "open" generica su spotify/chrome/edge/discord/explorer
        launch_res = await asyncio.to_thread(self._launcher.focus_or_launch, app, kill_switch=self._ks)
        if not launch_res.get("ok"):
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status=str(launch_res.get("status") or "unavailable"),
                summary=str(launch_res.get("error") or f"Impossibile aprire '{app}'."),
                error=str(launch_res.get("error") or "app_launch_failed"),
                error_code=str(launch_res.get("error_code") or "app_launch_failed"),
                data={"attempts": launch_res.get("attempts") or [], "suggestions": launch_res.get("suggestions") or []},
            )
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"'{app}' pronto/in primo piano", data=launch_res)


class FindDuplicatesTool(ToolAdapter):
    """Individua file duplicati reali tramite dimensione + hash SHA-256 dentro PathGuard."""

    def __init__(self, path_guard: PathGuard) -> None:
        self._path_guard = path_guard
        self._spec = ToolSpec(
            name="fs.find_duplicates",
            title="Trova file duplicati",
            description="Scansiona una cartella autorizzata (PathGuard) e rileva file duplicati reali tramite SHA-256 senza eliminare nulla.",
            category="fs",
            read_only=True,
            idempotent=True,
            parameters_schema={
                "type": "object",
                "required": ["path"],
                "properties": {
                    "path": {"type": "string"},
                    "max_files": {"type": "integer"},
                },
            },
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        raw_path = str(args.get("path") or "").strip()
        if not raw_path:
            raise ToolExecutionError("Parametro 'path' obbligatorio.", code="missing_path")
        _require_allowed_path(self._path_guard, raw_path, mode="read")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        root = _require_allowed_path(self._path_guard, str(args["path"]), mode="read")
        if not root.is_dir():
            raise ToolExecutionError(f"Cartella non trovata: {root}", code="dir_not_found")
        max_files = max(10, min(2000, int(args.get("max_files") or 500)))

        def _scan() -> dict[str, Any]:
            by_size: dict[int, list[Path]] = {}
            scanned = 0
            for dirpath, _dirnames, filenames in os.walk(root):
                for fname in filenames:
                    if scanned >= max_files:
                        break
                    fpath = Path(dirpath) / fname
                    try:
                        if fpath.is_symlink() or not fpath.is_file():
                            continue
                        size = fpath.stat().st_size
                        if size == 0:
                            continue
                        by_size.setdefault(size, []).append(fpath)
                        scanned += 1
                    except OSError:
                        continue
                if scanned >= max_files:
                    break

            groups: list[dict[str, Any]] = []
            wasted_bytes = 0
            for size, candidates in by_size.items():
                if len(candidates) < 2:
                    continue
                by_hash: dict[str, list[str]] = {}
                for cand in candidates:
                    try:
                        digest = _sha256_file(cand)
                        by_hash.setdefault(digest, []).append(str(cand))
                    except OSError:
                        continue
                for digest, paths in by_hash.items():
                    if len(paths) >= 2:
                        wasted_bytes += size * (len(paths) - 1)
                        groups.append({"sha256": digest, "size_bytes": size, "count": len(paths), "paths": paths})

            groups.sort(key=lambda g: g["size_bytes"] * (g["count"] - 1), reverse=True)
            return {
                "root": str(root),
                "scanned_files": scanned,
                "duplicate_groups": groups[:50],
                "groups_count": len(groups),
                "reclaimable_bytes": wasted_bytes,
            }

        data = await asyncio.to_thread(_scan)
        return ToolResult(
            ok=True,
            tool_name=self.spec.name,
            status="succeeded",
            summary=f"Scansionati {data['scanned_files']} file: {data['groups_count']} gruppi duplicati",
            data=data,
        )


class FileOrganizeTool(ToolAdapter):
    """Organizza file per categoria dentro PathGuard con anteprima dry_run predefinita (mai elimina)."""

    def __init__(self, path_guard: PathGuard) -> None:
        self._path_guard = path_guard
        self._spec = ToolSpec(
            name="fs.organize",
            title="Organizza file per categoria",
            description="Raggruppa i file di una cartella autorizzata in sottocartelle per categoria (dry_run=true di default, non elimina nulla).",
            category="fs",
            read_only=False,
            idempotent=False,
            parameters_schema={
                "type": "object",
                "required": ["path"],
                "properties": {
                    "path": {"type": "string"},
                    "dry_run": {"type": "boolean"},
                },
            },
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        raw_path = str(args.get("path") or "").strip()
        if not raw_path:
            raise ToolExecutionError("Parametro 'path' obbligatorio.", code="missing_path")
        _require_allowed_path(self._path_guard, raw_path, mode="write")

    @staticmethod
    def _category_for(filename: str) -> str:
        ext = Path(filename).suffix.lower()
        for category, exts in _DEFAULT_ORGANIZE_CATEGORIES.items():
            if ext in exts:
                return category
        return "Altro"

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        root = _require_allowed_path(self._path_guard, str(args["path"]), mode="write")
        if not root.is_dir():
            raise ToolExecutionError(f"Cartella non trovata: {root}", code="dir_not_found")
        dry_run = bool(args.get("dry_run", True))

        def _run() -> dict[str, Any]:
            plan: list[dict[str, str]] = []
            moved: list[dict[str, str]] = []
            for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
                if not entry.is_file() or entry.is_symlink():
                    continue
                if entry.name.startswith("."):
                    continue
                cat = self._category_for(entry.name)
                dest_dir = root / cat
                dest = dest_dir / entry.name
                # Evita sovrascritture: aggiungi suffisso numerico univoco.
                counter = 1
                while dest.exists():
                    dest = dest_dir / f"{entry.stem}_{counter}{entry.suffix}"
                    counter += 1
                plan.append({"source": str(entry), "destination": str(dest), "category": cat})
                if not dry_run:
                    _require_allowed_path(self._path_guard, str(dest_dir), mode="write")
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(entry), str(dest))
                    moved.append({"source": str(entry), "destination": str(dest), "category": cat})
            return {
                "root": str(root),
                "dry_run": dry_run,
                "planned_count": len(plan),
                "moved_count": len(moved),
                "items": (plan if dry_run else moved)[:100],
            }

        data = await asyncio.to_thread(_run)
        if dry_run:
            summary = f"Anteprima organizzazione: {data['planned_count']} file da spostare (nessuna modifica eseguita)"
        else:
            summary = f"Organizzati {data['moved_count']} file in categorie"
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=summary, data=data)


def build_computer_autonomy_tools(
    path_guard: PathGuard,
    kill_switch: KillSwitchController,
    launcher: WindowsAppLauncher | None = None,
    perception_engine: Any | None = None,
    app_adapters: ApplicationAdapterRegistry | None = None,
    vision_service: Any | None = None,
    browser_adapter: Any | None = None,
) -> list[ToolAdapter]:
    active_launcher = launcher or WindowsAppLauncher()
    app_action_tool = AppActionTool(path_guard, kill_switch, active_launcher, app_adapters=app_adapters)
    app_action_tool._browser_adapter = browser_adapter  # type: ignore[attr-defined]
    return [
        ScreenUnderstandingTool(perception_engine=perception_engine, vision_service=vision_service),
        InputControlTool(kill_switch, perception_engine=perception_engine),
        ClipboardTool(),
        MediaControlTool(),
        app_action_tool,
        FindDuplicatesTool(path_guard),
        FileOrganizeTool(path_guard),
    ]
