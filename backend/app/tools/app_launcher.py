"""Application Launcher dinamico per Windows 11 (e fallback cross-platform onesto).

Scopre realmente le applicazioni installate senza limitarsi a una lista statica:
- Win32 tramite Registry ``App Paths`` (HKLM/HKCU), ``Uninstall`` keys e collegamenti Start Menu (``.lnk``).
- Eseguibili su ``PATH``.
- Applicazioni di sistema e URI Windows ufficiali (es. ``ms-settings:``).
- App Microsoft Store / UWP tramite ``Get-StartApps`` non-admin (``shell:AppsFolder\\<AppID>``).

Principi di sicurezza:
- Nessuna elevazione amministrativa automatica, nessun bypass UAC.
- Nessun ``shell=True`` né esecuzione di comandi arbitrari.
- Si possono avviare esclusivamente voci effettivamente scoperte/verificate dal launcher.
- Verifica esito reale dopo il lancio (PID ancora attivo oppure rilevazione processo in esecuzione).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.tools.lifecycle import KillSwitchController

_ALIAS_MAP: dict[str, str] = {
    "google chrome": "chrome",
    "chrome": "chrome",
    "browser chrome": "chrome",
    "microsoft edge": "edge",
    "edge": "edge",
    "msedge": "edge",
    "mozilla firefox": "firefox",
    "firefox": "firefox",
    "discord": "discord",
    "steam": "steam",
    "spotify": "spotify",
    "telegram": "telegram",
    "whatsapp": "whatsapp",
    "blocco note": "notepad",
    "notepad": "notepad",
    "calcolatrice": "calculator",
    "calculator": "calculator",
    "calc": "calculator",
    "esplora file": "explorer",
    "esplora risorse": "explorer",
    "file explorer": "explorer",
    "explorer": "explorer",
    "impostazioni": "settings",
    "impostazioni di windows": "settings",
    "impostazioni windows": "settings",
    "windows settings": "settings",
    "settings": "settings",
    "impostazioni audio": "settings_sound",
    "audio": "settings_sound",
    "suono": "settings_sound",
    "impostazioni schermo": "settings_display",
    "schermo": "settings_display",
    "display": "settings_display",
    "impostazioni rete": "settings_network",
    "rete": "settings_network",
    "wifi": "settings_network",
    "wi-fi": "settings_network",
    "gestione attività": "taskmgr",
    "gestione attivita": "taskmgr",
    "task manager": "taskmgr",
    "taskmgr": "taskmgr",
    "visual studio code": "vscode",
    "vs code": "vscode",
    "vscode": "vscode",
    "code": "vscode",
    "paint": "paint",
    "mspaint": "paint",
    "terminale": "terminal",
    "windows terminal": "terminal",
    "terminal": "terminal",
    "word": "word",
    "microsoft word": "word",
    "excel": "excel",
    "microsoft excel": "excel",
    "powerpoint": "powerpoint",
    "outlook": "outlook",
    "obs": "obs",
    "obs studio": "obs",
    "vlc": "vlc",
}

# URI/eseguibili built-in sicuri e ufficiali di Windows 11.
_WINDOWS_BUILTIN_TARGETS: tuple[tuple[str, str, str, str], ...] = (
    ("settings", "Impostazioni di Windows", "uri", "ms-settings:"),
    ("settings_sound", "Impostazioni Audio", "uri", "ms-settings:sound"),
    ("settings_display", "Impostazioni Schermo", "uri", "ms-settings:display"),
    ("settings_network", "Impostazioni Rete", "uri", "ms-settings:network"),
    ("taskmgr", "Gestione attività", "exe", "taskmgr.exe"),
    ("explorer", "Esplora file", "exe", "explorer.exe"),
    ("notepad", "Blocco note", "exe", "notepad.exe"),
    ("calculator", "Calcolatrice", "exe", "calc.exe"),
    ("paint", "Paint", "exe", "mspaint.exe"),
    ("terminal", "Terminale Windows", "exe", "wt.exe"),
)

_WINDOWS_KNOWN_EXE_NAMES: dict[str, tuple[str, ...]] = {
    "chrome": ("chrome.exe",),
    "edge": ("msedge.exe",),
    "firefox": ("firefox.exe",),
    "discord": ("discord.exe", "update.exe"),
    "steam": ("steam.exe",),
    "spotify": ("spotify.exe",),
    "telegram": ("telegram.exe",),
    "vscode": ("code.exe",),
    "word": ("winword.exe",),
    "excel": ("excel.exe",),
    "powerpoint": ("powerpnt.exe",),
    "outlook": ("outlook.exe",),
    "obs": ("obs64.exe",),
    "vlc": ("vlc.exe",),
}

_POSIX_FALLBACK_BINARIES: dict[str, tuple[str, ...]] = {
    "chrome": ("google-chrome", "chromium", "chromium-browser"),
    "firefox": ("firefox",),
    "vscode": ("code",),
    "discord": ("discord",),
    "steam": ("steam",),
    "spotify": ("spotify",),
    "vlc": ("vlc",),
    "terminal": ("x-terminal-emulator", "gnome-terminal", "konsole"),
    "explorer": ("xdg-open",),
}

_SAFE_URI_RE = re.compile(r"^(?:ms-settings:[a-z0-9\-/]*|shell:AppsFolder\\[A-Za-z0-9._!{}\-]+)$", re.IGNORECASE)


def normalize_app_name(raw: str) -> str:
    cleaned = re.sub(r"^(?:l'|il\s+|la\s+|le\s+|lo\s+|the\s+)", "", raw.strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,!?;:\"'")
    return _ALIAS_MAP.get(cleaned, cleaned)


@dataclass(frozen=True, slots=True)
class DiscoveredApp:
    id: str
    name: str
    source: str  # builtin | app_paths | start_menu | registry_uninstall | path | uwp
    kind: str  # exe | lnk | uri | uwp
    target: str
    process_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "source": self.source,
            "kind": self.kind,
            "target": self.target,
            "process_hint": self.process_hint,
        }


def _clean_icon_exe(raw_icon: str) -> str | None:
    if not raw_icon:
        return None
    cleaned = raw_icon.strip().strip('"')
    cleaned = re.sub(r",\s*-?\d+$", "", cleaned).strip().strip('"')
    if cleaned.lower().endswith(".exe") and os.path.isfile(cleaned):
        return cleaned
    return None


def _find_running_pids(hint: str) -> list[int]:
    needle = hint.strip().lower().removesuffix(".exe")
    if not needle:
        return []
    pids: list[int] = []
    try:
        import psutil  # type: ignore[import-not-found]

        for p in psutil.process_iter(["pid", "name"]):
            try:
                pname = str(p.info.get("name") or "").lower().removesuffix(".exe")
                if pname == needle or (len(needle) >= 4 and needle in pname):
                    pids.append(int(p.info["pid"]))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return pids[:10]
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            res = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            for line in (res.stdout or "").splitlines():
                parts = [p.strip('"') for p in line.split('","')]
                if len(parts) >= 2:
                    pname = parts[0].lower().removesuffix(".exe")
                    if pname == needle:
                        try:
                            pids.append(int(parts[1]))
                        except ValueError:
                            continue
        except Exception:
            pass
    return pids[:10]


class WindowsAppLauncher:
    """Scopre e avvia applicazioni reali installate su Windows 11 senza elevazione."""

    def __init__(self, *, cache_ttl_seconds: float = 45.0) -> None:
        self._cache_ttl = max(5.0, cache_ttl_seconds)
        self._cache: list[DiscoveredApp] = []
        self._cache_at = 0.0

    def discover_apps(self, *, force_refresh: bool = False) -> list[DiscoveredApp]:
        now = time.monotonic()
        if not force_refresh and self._cache and (now - self._cache_at) < self._cache_ttl:
            return list(self._cache)

        apps: dict[str, DiscoveredApp] = {}

        def _add(entry: DiscoveredApp) -> None:
            key = normalize_app_name(entry.name)
            if not key:
                return
            if entry.id not in apps:
                apps[entry.id] = entry
            if key not in apps:
                apps[key] = entry

        if sys.platform == "win32":
            self._discover_windows_builtins(_add)
            self._discover_windows_app_paths(_add)
            self._discover_windows_start_menu(_add)
            self._discover_windows_uninstall_registry(_add)
            self._discover_windows_uwp_start_apps(_add)
        else:
            for app_id, binaries in _POSIX_FALLBACK_BINARIES.items():
                for binary in binaries:
                    resolved = shutil.which(binary)
                    if resolved:
                        _add(
                            DiscoveredApp(
                                id=app_id,
                                name=app_id.title(),
                                source="path",
                                kind="exe",
                                target=resolved,
                                process_hint=binary,
                            )
                        )
                        break

        unique: dict[tuple[str, str], DiscoveredApp] = {}
        for item in apps.values():
            unique[(item.kind, item.target.lower())] = item
        result = sorted(unique.values(), key=lambda a: a.name.lower())
        self._cache = result
        self._cache_at = now
        return list(result)

    def _discover_windows_builtins(self, add_fn: Any) -> None:
        for app_id, label, kind, target in _WINDOWS_BUILTIN_TARGETS:
            if kind == "uri":
                add_fn(DiscoveredApp(app_id, label, "builtin", "uri", target, ""))
            else:
                resolved = shutil.which(target)
                if resolved:
                    add_fn(DiscoveredApp(app_id, label, "builtin", "exe", resolved, Path(resolved).stem))

    def _discover_windows_app_paths(self, add_fn: Any) -> None:
        try:
            import winreg  # type: ignore[import-not-found]
        except Exception:
            return
        subkey_root = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, subkey_root) as key:
                    i = 0
                    while True:
                        try:
                            name = winreg.EnumKey(key, i)
                        except OSError:
                            break
                        i += 1
                        try:
                            with winreg.OpenKey(key, name) as app_key:
                                raw_val, _ = winreg.QueryValueEx(app_key, "")
                                exe = str(raw_val).strip().strip('"')
                                if exe and os.path.isfile(exe):
                                    stem = Path(name).stem.lower()
                                    app_id = normalize_app_name(stem)
                                    add_fn(
                                        DiscoveredApp(
                                            id=app_id,
                                            name=Path(name).stem,
                                            source="app_paths",
                                            kind="exe",
                                            target=exe,
                                            process_hint=Path(exe).stem,
                                        )
                                    )
                        except OSError:
                            continue
            except OSError:
                continue

    def _discover_windows_start_menu(self, add_fn: Any) -> None:
        roots = [
            os.environ.get("APPDATA", "") and os.path.join(os.environ["APPDATA"], r"Microsoft\Windows\Start Menu\Programs"),
            os.environ.get("PROGRAMDATA", "") and os.path.join(os.environ["PROGRAMDATA"], r"Microsoft\Windows\Start Menu\Programs"),
        ]
        skip_tokens = ("uninstall", "disinstalla", "readme", "help", "guida", "website", "documentation")
        for root in roots:
            if not root or not os.path.isdir(root):
                continue
            for dirpath, _dirnames, filenames in os.walk(root):
                for fname in filenames:
                    if not fname.lower().endswith(".lnk"):
                        continue
                    stem = Path(fname).stem
                    low = stem.lower()
                    if any(tok in low for tok in skip_tokens):
                        continue
                    full = os.path.join(dirpath, fname)
                    add_fn(
                        DiscoveredApp(
                            id=normalize_app_name(stem),
                            name=stem,
                            source="start_menu",
                            kind="lnk",
                            target=full,
                            process_hint=stem,
                        )
                    )

    def _discover_windows_uninstall_registry(self, add_fn: Any) -> None:
        try:
            import winreg  # type: ignore[import-not-found]
        except Exception:
            return
        roots = (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        )
        for hive, path in roots:
            try:
                with winreg.OpenKey(hive, path) as key:
                    i = 0
                    while True:
                        try:
                            sub = winreg.EnumKey(key, i)
                        except OSError:
                            break
                        i += 1
                        try:
                            with winreg.OpenKey(key, sub) as item:
                                name, _ = winreg.QueryValueEx(item, "DisplayName")
                                display = str(name).strip()
                                if not display:
                                    continue
                                icon_exe = None
                                try:
                                    icon_raw, _ = winreg.QueryValueEx(item, "DisplayIcon")
                                    icon_exe = _clean_icon_exe(str(icon_raw))
                                except OSError:
                                    pass
                                if icon_exe and "unins" not in Path(icon_exe).name.lower():
                                    add_fn(
                                        DiscoveredApp(
                                            id=normalize_app_name(display),
                                            name=display,
                                            source="registry_uninstall",
                                            kind="exe",
                                            target=icon_exe,
                                            process_hint=Path(icon_exe).stem,
                                        )
                                    )
                        except OSError:
                            continue
            except OSError:
                continue

    def _discover_windows_uwp_start_apps(self, add_fn: Any) -> None:
        # Solo lettura non-admin delle app del menu Start (include UWP / Microsoft Store).
        try:
            import json

            ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
            if not ps:
                return
            res = subprocess.run(
                [
                    ps,
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress",
                ],
                capture_output=True,
                text=True,
                timeout=6,
                check=False,
            )
            if res.returncode != 0 or not (res.stdout or "").strip():
                return
            raw = json.loads(res.stdout)
            entries = raw if isinstance(raw, list) else [raw]
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("Name") or "").strip()
                app_id = str(entry.get("AppID") or "").strip()
                if not name or not app_id:
                    continue
                if "!" in app_id or app_id.startswith("{"):
                    target = f"shell:AppsFolder\\{app_id}"
                    if _SAFE_URI_RE.match(target):
                        add_fn(
                            DiscoveredApp(
                                id=normalize_app_name(name),
                                name=name,
                                source="uwp",
                                kind="uwp",
                                target=target,
                                process_hint=name.split()[0],
                            )
                        )
        except Exception:
            return

    def resolve(self, query: str) -> tuple[DiscoveredApp | None, list[str]]:
        raw = query.strip()
        if not raw:
            return None, []
        norm = normalize_app_name(raw)
        raw_low = raw.lower()
        apps = self.discover_apps()

        # 1. Match esatto per ID normalizzato o nome
        for app in apps:
            if app.id == norm or app.name.lower() == norm or app.name.lower() == raw_low:
                return app, []

        # 2. Match su nomi eseguibili noti (es. chrome -> chrome.exe)
        if sys.platform == "win32" and norm in _WINDOWS_KNOWN_EXE_NAMES:
            for exe_name in _WINDOWS_KNOWN_EXE_NAMES[norm]:
                resolved = shutil.which(exe_name)
                if resolved:
                    return (
                        DiscoveredApp(norm, norm.title(), "path", "exe", resolved, Path(resolved).stem),
                        [],
                    )
                for app in apps:
                    if Path(app.target).name.lower() == exe_name:
                        return app, []

        # 3. Match per prefisso o sottostringa (es. "chrome" -> "Google Chrome")
        partials = [
            app
            for app in apps
            if norm in app.name.lower() or norm in app.id or (len(app.id) >= 3 and app.id in norm)
        ]
        if partials:
            # Preferisci eseguibili diretti o shortcut esatti rispetto a uninstall hints
            source_rank = {"builtin": 0, "app_paths": 1, "path": 2, "start_menu": 3, "uwp": 4, "registry_uninstall": 5}
            partials.sort(key=lambda a: (source_rank.get(a.source, 9), len(a.name)))
            return partials[0], [p.name for p in partials[1:5]]

        # 4. Suggerimenti simili onesti
        suggestions = [
            app.name for app in apps if any(tok in app.name.lower() for tok in norm.split() if len(tok) >= 3)
        ][:5]
        return None, suggestions

    def launch(self, query: str, *, kill_switch: KillSwitchController | None = None) -> dict[str, Any]:
        app, suggestions = self.resolve(query)
        if app is None:
            return {
                "ok": False,
                "status": "unavailable",
                "error_code": "app_not_found",
                "error": (
                    f"Applicazione '{query}' non trovata tra le app installate sul computer."
                    + (f" Simili rilevate: {', '.join(suggestions)}." if suggestions else "")
                ),
                "suggestions": suggestions,
            }

        existing_pids = _find_running_pids(app.process_hint or app.id)
        try:
            if app.kind == "exe":
                if not os.path.isfile(app.target):
                    return {
                        "ok": False,
                        "status": "unavailable",
                        "error_code": "app_missing",
                        "error": f"Eseguibile non trovato sul disco: {app.target}",
                    }
                proc = subprocess.Popen(
                    [app.target],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    shell=False,
                )
                if kill_switch is not None:
                    kill_switch.register_subprocess(proc)
                time.sleep(0.25)
                exit_code = proc.poll()
                if exit_code is not None and exit_code != 0:
                    return {
                        "ok": False,
                        "status": "failed",
                        "error_code": "app_exit_error",
                        "error": f"'{app.name}' è terminata subito con codice di errore {exit_code}.",
                        "app": app.to_dict(),
                    }
                return {
                    "ok": True,
                    "status": "succeeded",
                    "app": app.to_dict(),
                    "pid": proc.pid,
                    "already_running": bool(existing_pids),
                    "existing_pids": existing_pids,
                    "verified": exit_code is None or bool(_find_running_pids(app.process_hint or app.id)),
                }

            if sys.platform == "win32" and app.kind in ("lnk", "uri", "uwp"):
                if app.kind == "lnk" and not os.path.isfile(app.target):
                    return {
                        "ok": False,
                        "status": "unavailable",
                        "error_code": "shortcut_missing",
                        "error": f"Collegamento non trovato: {app.target}",
                    }
                if app.kind in ("uri", "uwp") and not _SAFE_URI_RE.match(app.target):
                    return {
                        "ok": False,
                        "status": "denied",
                        "error_code": "unsafe_app_target",
                        "error": "Target URI/UWP non consentito dalle regole di sicurezza.",
                    }
                os.startfile(app.target)  # type: ignore[attr-defined]
                time.sleep(0.35)
                running_after = _find_running_pids(app.process_hint or app.id)
                return {
                    "ok": True,
                    "status": "succeeded",
                    "app": app.to_dict(),
                    "pid": running_after[0] if running_after else None,
                    "already_running": bool(existing_pids),
                    "verified": bool(running_after) or app.kind in ("uri", "uwp"),
                }

            return {
                "ok": False,
                "status": "unavailable",
                "error_code": "unsupported_platform",
                "error": f"Lancio '{app.kind}' supportato solo su Windows 11.",
            }
        except OSError as exc:
            return {
                "ok": False,
                "status": "failed",
                "error_code": "launch_failed",
                "error": f"Impossibile avviare '{app.name}': {exc}",
                "app": app.to_dict(),
            }

    def focus_or_launch(self, query: str, *, kill_switch: KillSwitchController | None = None) -> dict[str, Any]:
        """Se l'app è già aperta su Windows 11 porta la finestra in primo piano; altrimenti la avvia."""
        if sys.platform == "win32":
            norm = normalize_app_name(query)
            app, _ = self.resolve(query)
            needle = (app.name if app else query).strip().lower()
            hint = (app.process_hint if app else norm).strip().lower()
            try:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.windll.user32  # type: ignore[attr-defined]
                matched_hwnd: int | None = None
                matched_title = ""

                @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # type: ignore[attr-defined]
                def _enum(hwnd: int, _lparam: int) -> bool:
                    nonlocal matched_hwnd, matched_title
                    if matched_hwnd is not None:
                        return False
                    if user32.IsWindowVisible(hwnd):
                        length = user32.GetWindowTextLengthW(hwnd)
                        if length > 0:
                            buf = ctypes.create_unicode_buffer(length + 1)
                            user32.GetWindowTextW(hwnd, buf, length + 1)
                            title = buf.value.strip()
                            low = title.lower()
                            if (needle and needle in low) or (hint and len(hint) >= 3 and hint in low):
                                matched_hwnd = int(hwnd)
                                matched_title = title
                                return False
                    return True

                user32.EnumWindows(_enum, 0)
                if matched_hwnd is not None:
                    SW_RESTORE = 9
                    user32.ShowWindow(matched_hwnd, SW_RESTORE)
                    user32.SetForegroundWindow(matched_hwnd)
                    return {
                        "ok": True,
                        "status": "succeeded",
                        "focused_existing": True,
                        "already_running": True,
                        "hwnd": matched_hwnd,
                        "window_title": matched_title,
                        "app": app.to_dict() if app else {"id": norm, "name": query},
                        "verified": True,
                    }
            except Exception:
                pass
        return self.launch(query, kill_switch=kill_switch)
