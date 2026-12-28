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
from app.tools.app_launcher import WindowsAppLauncher
from app.tools.base import ToolAdapter, ToolAvailability, ToolContext, ToolExecutionError, ToolResult, ToolSpec
from app.tools.lifecycle import KillSwitchController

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
    res = path_guard.validate(raw_path, mode=mode)  # type: ignore[arg-type]
    if not res.allowed or not res.canonical_path:
        raise ToolExecutionError(res.reason or "Percorso non autorizzato da PathGuard.", code=res.violation_code or "path_denied")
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

    def __init__(self) -> None:
        self._spec = ToolSpec(
            name="os.screen_read",
            title="Comprensione schermo",
            description="Legge titolo/dimensioni della finestra attiva e, se installati localmente, esegue screenshot/OCR locali senza cloud.",
            category="os",
            read_only=True,
            idempotent=True,
            platform="windows",
            parameters_schema={
                "type": "object",
                "properties": {
                    "include_ocr": {"type": "boolean"},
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
                reason="Lettura schermo nativa disponibile solo su Windows 11.",
                platform="windows",
            )
        return ToolAvailability(
            available=True,
            reason="Finestra attiva disponibile tramite user32; OCR locale opzionale (mss/PIL + pytesseract).",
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
                "ocr_text": None,
                "local_only": True,
            }

            if include_ocr:
                try:
                    import mss  # type: ignore[import-not-found]
                    import pytesseract  # type: ignore[import-not-found]
                    from PIL import Image  # type: ignore[import-not-found]

                    with mss.mss() as sct:
                        monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                        shot = sct.grab(monitor)
                        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                    text = str(pytesseract.image_to_string(img, lang="ita+eng") or "").strip()
                    data["ocr_available"] = True
                    data["ocr_text"] = redact_secrets(text)[:4000]
                except Exception as exc:
                    data["ocr_reason"] = f"OCR locale non disponibile ({exc.__class__.__name__}). Installa mss, pillow e pytesseract."
            return data

        data = await asyncio.to_thread(_run)
        title = data["active_window"]["title"] or "(senza titolo)"
        return ToolResult(
            ok=True,
            tool_name=self.spec.name,
            status="succeeded",
            summary=f"Finestra attiva: {title}",
            data=data,
        )


class InputControlTool(ToolAdapter):
    """Controllo mouse e tastiera su Windows 11 (SEMPRE HIGH, abortabile dal Kill Switch)."""

    def __init__(self, kill_switch: KillSwitchController) -> None:
        self._ks = kill_switch
        self._spec = ToolSpec(
            name="os.input_control",
            title="Controllo mouse e tastiera",
            description="Esegue clic, scroll, drag, digitazione e scorciatoie su Windows 11 (sempre HIGH, richiede approvazione GUI).",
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
                        "enum": ["click", "double_click", "right_click", "scroll", "drag", "type_text", "hotkey"],
                    },
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "to_x": {"type": "integer"},
                    "to_y": {"type": "integer"},
                    "delta": {"type": "integer"},
                    "text": {"type": "string"},
                    "keys": {"type": "array", "items": {"type": "string"}},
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
                reason="Controllo mouse/tastiera disponibile solo su Windows 11.",
                platform="windows",
            )
        return ToolAvailability(available=True, reason="Disponibile tramite Win32 user32/keybd_event (HIGH).", platform="windows")

    def validate_args(self, args: Mapping[str, Any]) -> None:
        action = str(args.get("action") or "").strip().lower()
        allowed = {"click", "double_click", "right_click", "scroll", "drag", "type_text", "hotkey"}
        if action not in allowed:
            raise ToolExecutionError(f"Azione input non valida: {action}.", code="invalid_action")
        if action in {"click", "double_click", "right_click"}:
            if args.get("x") is None or args.get("y") is None:
                raise ToolExecutionError("Parametri 'x' e 'y' obbligatori per il clic.", code="missing_coords")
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

        def _run() -> dict[str, Any]:
            import ctypes
            import time

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            MOUSEEVENTF_LEFTDOWN = 0x0002
            MOUSEEVENTF_LEFTUP = 0x0004
            MOUSEEVENTF_RIGHTDOWN = 0x0008
            MOUSEEVENTF_RIGHTUP = 0x0010
            MOUSEEVENTF_WHEEL = 0x0800
            KEYEVENTF_KEYUP = 0x0002

            if action in {"click", "double_click", "right_click"}:
                x, y = int(args["x"]), int(args["y"])
                user32.SetCursorPos(x, y)
                if action == "right_click":
                    user32.mouse_event(MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
                    user32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
                else:
                    clicks = 2 if action == "double_click" else 1
                    for _ in range(clicks):
                        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                        if clicks == 2:
                            time.sleep(0.06)
                return {"action": action, "x": x, "y": y}

            if action == "scroll":
                delta = max(-2400, min(2400, int(args.get("delta") or -120)))
                user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
                return {"action": action, "delta": delta}

            if action == "drag":
                x, y, tx, ty = int(args["x"]), int(args["y"]), int(args["to_x"]), int(args["to_y"])
                user32.SetCursorPos(x, y)
                user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                steps = 12
                for i in range(1, steps + 1):
                    if self._ks.is_active:
                        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                        raise ToolExecutionError("Drag interrotto dal Kill Switch.", code="kill_switch_active")
                    nx = int(x + (tx - x) * (i / steps))
                    ny = int(y + (ty - y) * (i / steps))
                    user32.SetCursorPos(nx, ny)
                    time.sleep(0.015)
                user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                return {"action": action, "from": [x, y], "to": [tx, ty]}

            if action == "hotkey":
                vks: list[int] = []
                for raw_key in args["keys"]:
                    k = str(raw_key).strip().lower()
                    if k in _HOTKEY_MAP:
                        vks.append(_HOTKEY_MAP[k])
                    elif len(k) == 1 and k.isascii() and (k.isalnum()):
                        vks.append(ord(k.upper()))
                    else:
                        raise ToolExecutionError(f"Tasto non supportato: {raw_key}", code="unsupported_key")
                for vk in vks:
                    user32.keybd_event(vk, 0, 0, 0)
                for vk in reversed(vks):
                    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
                return {"action": action, "keys": [str(k) for k in args["keys"]]}

            # type_text via SendInput Unicode (nessuna esecuzione shell)
            text = str(args["text"])
            INPUT_KEYBOARD = 1
            KEYEVENTF_UNICODE = 0x0004

            class _KEYBDINPUT(ctypes.Structure):
                _fields_ = [
                    ("wVk", ctypes.c_ushort),
                    ("wScan", ctypes.c_ushort),
                    ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.c_void_p),
                ]

            class _INPUT_UNION(ctypes.Union):
                _fields_ = [("ki", _KEYBDINPUT)]

            class _INPUT(ctypes.Structure):
                _fields_ = [("type", ctypes.c_ulong), ("union", _INPUT_UNION)]

            for ch in text:
                if self._ks.is_active:
                    raise ToolExecutionError("Digitazione interrotta dal Kill Switch.", code="kill_switch_active")
                code = ord(ch)
                down = _INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, None)))
                up = _INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, None)))
                user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(_INPUT))
                user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(_INPUT))
            return {"action": action, "length": len(text)}

        data = await asyncio.to_thread(_run)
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
                res = subprocess.run(
                    [ps, "-NoProfile", "-NonInteractive", "-Command", "Get-Clipboard -Raw"],
                    capture_output=True,
                    text=True,
                    timeout=4,
                    check=False,
                )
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
            res = subprocess.run(
                [ps, "-NoProfile", "-NonInteractive", "-Command", "Set-Clipboard -Value $env:JARVIS_CLIP_TEXT"],
                capture_output=True,
                text=True,
                timeout=4,
                env=env,
                check=False,
            )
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


class MediaControlTool(ToolAdapter):
    """Controllo multimediale Windows tramite tasti virtuali standard (LOW)."""

    def __init__(self) -> None:
        self._spec = ToolSpec(
            name="os.media_control",
            title="Controllo media e volume",
            description="Gestisce riproduzione multimediale e volume su Windows 11 (play/pausa, successivo, precedente, volume, muto).",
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
                        "enum": list(_MEDIA_VIRTUAL_KEYS.keys()),
                    },
                    "steps": {"type": "integer"},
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
        return ToolAvailability(available=True, reason="Disponibile tramite tasti virtuali media Windows.", platform="windows")

    def validate_args(self, args: Mapping[str, Any]) -> None:
        action = str(args.get("action") or "").strip().lower()
        if action not in _MEDIA_VIRTUAL_KEYS:
            raise ToolExecutionError(f"Azione media non valida: {action}.", code="invalid_action")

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


class AppActionTool(ToolAdapter):
    """Azioni contestuali sicure su app comuni (Spotify, Chrome/Edge, Discord, Office)."""

    def __init__(self, path_guard: PathGuard, kill_switch: KillSwitchController, launcher: WindowsAppLauncher | None = None) -> None:
        self._path_guard = path_guard
        self._ks = kill_switch
        self._launcher = launcher or WindowsAppLauncher()
        self._spec = ToolSpec(
            name="os.app_action",
            title="Azioni rapide su applicazioni",
            description="Esegue azioni sicure: ricerca Spotify, apertura URL HTTPS su Chrome/Edge, bozza Discord (mai invio automatico), apertura documenti Office autorizzati.",
            category="os",
            read_only=False,
            idempotent=False,
            platform="windows",
            parameters_schema={
                "type": "object",
                "required": ["app", "action"],
                "properties": {
                    "app": {"type": "string", "enum": ["spotify", "chrome", "edge", "discord", "office"]},
                    "action": {"type": "string"},
                    "query": {"type": "string"},
                    "url": {"type": "string"},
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
        return ToolAvailability(available=True, reason="Disponibile per Spotify, Chrome/Edge, Discord (solo bozza) e Office (PathGuard).", platform="windows")

    def validate_args(self, args: Mapping[str, Any]) -> None:
        app = str(args.get("app") or "").strip().lower()
        action = str(args.get("action") or "").strip().lower()
        if app not in {"spotify", "chrome", "edge", "discord", "office"}:
            raise ToolExecutionError("Applicazione non supportata per os.app_action.", code="unsupported_app")
        if app == "spotify" and action not in {"open", "search"}:
            raise ToolExecutionError("Azioni Spotify valide: open, search.", code="invalid_action")
        if app in {"chrome", "edge"} and action not in {"open", "open_url"}:
            raise ToolExecutionError("Azioni browser valide: open, open_url.", code="invalid_action")
        if app == "discord" and action not in {"open", "draft_message"}:
            raise ToolExecutionError("Azioni Discord valide: open, draft_message (invio automatico bloccato).", code="invalid_action")
        if app == "office" and action != "open_document":
            raise ToolExecutionError("Azione Office valida: open_document.", code="invalid_action")

        if app in {"chrome", "edge"} and action == "open_url":
            _validate_https_url(str(args.get("url") or ""))
        if app == "spotify" and action == "search" and not _sanitize_search_term(str(args.get("query") or "")):
            raise ToolExecutionError("Parametro 'query' obbligatorio per la ricerca su Spotify.", code="missing_query")
        if app == "office":
            raw_path = str(args.get("path") or "").strip()
            if not raw_path:
                raise ToolExecutionError("Parametro 'path' obbligatorio per aprire un documento.", code="missing_path")
            resolved = _require_allowed_path(self._path_guard, raw_path, mode="read")
            if resolved.suffix.lower() not in _OFFICE_EXTENSIONS:
                raise ToolExecutionError("Estensione documento non consentita per open_document.", code="unsupported_extension")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        app = str(args["app"]).strip().lower()
        action = str(args["action"]).strip().lower()

        if app == "spotify" and action == "search":
            term = _sanitize_search_term(str(args.get("query") or ""))
            uri = f"spotify:search:{urllib.parse.quote(term)}"
            if sys.platform != "win32":
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status="unavailable",
                    summary=f"Ricerca Spotify preparata ma apribile solo su Windows 11 ({uri}).",
                    error="Eseguire su Windows 11 per aprire Spotify.",
                    error_code="windows_only",
                    data={"uri": uri, "query": term},
                )
            os.startfile(uri)  # type: ignore[attr-defined]
            return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Aperta ricerca Spotify per '{term}'", data={"uri": uri, "query": term})

        if app in {"chrome", "edge"} and action == "open_url":
            safe_url = _validate_https_url(str(args["url"]))
            if sys.platform != "win32":
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status="unavailable",
                    summary=f"URL HTTPS validato ma apertura browser desktop disponibile solo su Windows 11.",
                    error="Eseguire su Windows 11 per aprire il browser.",
                    error_code="windows_only",
                    data={"url": safe_url, "app": app},
                )
            target_app, _ = await asyncio.to_thread(self._launcher.resolve, app)
            if target_app is not None and target_app.kind == "exe" and os.path.isfile(target_app.target):
                proc = subprocess.Popen([target_app.target, safe_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
                self._ks.register_subprocess(proc)
                return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Aperto URL HTTPS in {target_app.name}", data={"url": safe_url, "pid": proc.pid})
            os.startfile(safe_url)  # type: ignore[attr-defined]
            return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Aperto URL HTTPS nel browser predefinito", data={"url": safe_url})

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

        # Azione "open" generica su spotify/chrome/edge/discord
        launch_res = await asyncio.to_thread(self._launcher.focus_or_launch, app, kill_switch=self._ks)
        if not launch_res.get("ok"):
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status=str(launch_res.get("status") or "unavailable"),
                summary=str(launch_res.get("error") or f"Impossibile aprire '{app}'."),
                error=str(launch_res.get("error") or "app_launch_failed"),
                error_code=str(launch_res.get("error_code") or "app_launch_failed"),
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
) -> list[ToolAdapter]:
    active_launcher = launcher or WindowsAppLauncher()
    return [
        ScreenUnderstandingTool(),
        InputControlTool(kill_switch),
        ClipboardTool(),
        MediaControlTool(),
        AppActionTool(path_guard, kill_switch, active_launcher),
        FindDuplicatesTool(path_guard),
        FileOrganizeTool(path_guard),
    ]
