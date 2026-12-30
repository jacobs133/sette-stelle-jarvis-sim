"""Helper Win32/PowerShell condivisi per DPI awareness, monitor reali, UIA e SendInput x64 (JARVIS v0.5.2).

Obiettivi:
- Garantire struct ``INPUT`` di dimensione corretta su Windows 11 64-bit (40 byte con ``MOUSEINPUT``).
- Attivare DPI awareness Per-Monitor V2 in modo idempotente prima di leggere coordinate/monitor.
- Forzare output UTF-8 e decodifica tollerante su tutte le chiamate PowerShell (fix CP1252/CP850 Windows IT).
- Normalizzare JSON PowerShell (``ConvertTo-Json`` emette un oggetto singolo al posto di una lista quando c'è 1 elemento).
- Risoluzione del monitor reale che contiene una finestra tramite ``MonitorFromWindow``.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from typing import Any

_DPI_LOCK = threading.Lock()
_DPI_MODE: str | None = None

_PS_UTF8_PREFIX = (
    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
    "$OutputEncoding = [System.Text.Encoding]::UTF8; "
)


def expected_win32_input_size(pointer_size: int = 8) -> int:
    """Restituisce la dimensione attesa di ``INPUT`` Win32 (40 byte su x64, 28 byte su x86)."""
    return 40 if pointer_size >= 8 else 28


def build_win32_input_types(ctypes_mod: Any) -> tuple[Any, Any, Any, Any, Any]:
    """Costruisce ``MOUSEINPUT``, ``KEYBDINPUT``, ``HARDWAREINPUT``, ``INPUT_UNION`` e ``INPUT`` completi.

    Su Windows 11 64-bit, ``SendInput`` rifiuta silenziosamente qualsiasi struct ``INPUT``
    che non includa ``MOUSEINPUT`` nella union (32 byte invece di 40 byte).
    """
    class _MOUSEINPUT(ctypes_mod.Structure):
        _fields_ = [
            ("dx", ctypes_mod.c_int32),
            ("dy", ctypes_mod.c_int32),
            ("mouseData", ctypes_mod.c_uint32),
            ("dwFlags", ctypes_mod.c_uint32),
            ("time", ctypes_mod.c_uint32),
            ("dwExtraInfo", ctypes_mod.c_void_p),
        ]

    class _KEYBDINPUT(ctypes_mod.Structure):
        _fields_ = [
            ("wVk", ctypes_mod.c_ushort),
            ("wScan", ctypes_mod.c_ushort),
            ("dwFlags", ctypes_mod.c_uint32),
            ("time", ctypes_mod.c_uint32),
            ("dwExtraInfo", ctypes_mod.c_void_p),
        ]

    class _HARDWAREINPUT(ctypes_mod.Structure):
        _fields_ = [
            ("uMsg", ctypes_mod.c_uint32),
            ("wParamL", ctypes_mod.c_ushort),
            ("wParamH", ctypes_mod.c_ushort),
        ]

    class _INPUT_UNION(ctypes_mod.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(ctypes_mod.Structure):
        _fields_ = [
            ("type", ctypes_mod.c_uint32),
            ("union", _INPUT_UNION),
        ]

    return _MOUSEINPUT, _KEYBDINPUT, _HARDWAREINPUT, _INPUT_UNION, _INPUT


def enable_dpi_awareness() -> str:
    """Abilita DPI awareness Per-Monitor V2 in modo idempotente su Windows 11."""
    global _DPI_MODE
    if sys.platform != "win32":
        return "non_windows"
    with _DPI_LOCK:
        if _DPI_MODE is not None:
            return _DPI_MODE
        try:
            import ctypes

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            try:
                fn = getattr(user32, "SetProcessDpiAwarenessContext", None)
                if fn is not None:
                    fn.argtypes = [ctypes.c_void_p]
                    fn.restype = ctypes.c_int
                    # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
                    if fn(ctypes.c_void_p(-4)):
                        _DPI_MODE = "per_monitor_v2"
                        return _DPI_MODE
            except Exception:
                pass
            try:
                shcore = ctypes.windll.shcore  # type: ignore[attr-defined]
                # PROCESS_PER_MONITOR_DPI_AWARE = 2
                hr = shcore.SetProcessDpiAwareness(2)
                if hr in (0, -2147024891):  # S_OK or E_ACCESSDENIED (già impostato)
                    _DPI_MODE = "per_monitor"
                    return _DPI_MODE
            except Exception:
                pass
            try:
                if user32.SetProcessDPIAware():
                    _DPI_MODE = "system"
                    return _DPI_MODE
            except Exception:
                pass
            _DPI_MODE = "unavailable"
        except Exception:
            _DPI_MODE = "unavailable"
        return _DPI_MODE


def get_window_dpi_scaling(hwnd: int = 0) -> float:
    """Legge il fattore di scaling DPI reale della finestra/sistema (es. 1.0, 1.25, 1.5, 2.0)."""
    if sys.platform != "win32":
        return 1.0
    try:
        import ctypes

        enable_dpi_awareness()
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        dpi = 0
        if hwnd:
            fn = getattr(user32, "GetDpiForWindow", None)
            if fn is not None:
                dpi = int(fn(hwnd) or 0)
        if dpi <= 0:
            fn_sys = getattr(user32, "GetDpiForSystem", None)
            if fn_sys is not None:
                dpi = int(fn_sys() or 0)
        if dpi <= 0:
            hdc = user32.GetDC(0)
            if hdc:
                try:
                    gdi32 = ctypes.windll.gdi32  # type: ignore[attr-defined]
                    dpi = int(gdi32.GetDeviceCaps(hdc, 88) or 0)  # LOGPIXELSX
                finally:
                    user32.ReleaseDC(0, hdc)
        if dpi > 0:
            return round(max(0.5, min(4.0, dpi / 96.0)), 3)
    except Exception:
        pass
    return 1.0


def get_monitor_info_for_window(hwnd: int) -> dict[str, Any] | None:
    """Restituisce l'area di lavoro reale del monitor che contiene ``hwnd`` (multi-monitor safe)."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        enable_dpi_awareness()
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        MONITOR_DEFAULTTONEAREST = 2
        hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return None

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return None
        wa = mi.rcWork
        mon = mi.rcMonitor
        dpi_scale = get_window_dpi_scaling(hwnd)
        try:
            shcore = ctypes.windll.shcore  # type: ignore[attr-defined]
            dx = ctypes.c_uint(0)
            dy = ctypes.c_uint(0)
            if shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0 and dx.value > 0:
                dpi_scale = round(max(0.5, min(4.0, dx.value / 96.0)), 3)
        except Exception:
            pass
        return {
            "left": int(wa.left),
            "top": int(wa.top),
            "width": max(1, int(wa.right - wa.left)),
            "height": max(1, int(wa.bottom - wa.top)),
            "monitor_left": int(mon.left),
            "monitor_top": int(mon.top),
            "monitor_width": max(1, int(mon.right - mon.left)),
            "monitor_height": max(1, int(mon.bottom - mon.top)),
            "primary": bool(mi.dwFlags & 1),
            "dpi_scaling": dpi_scale,
        }
    except Exception:
        return None


def verify_foreground_window(user32: Any, hwnd: int, *, attempts: int = 3, delay_s: float = 0.08) -> bool:
    """Verifica onestamente che la finestra ``hwnd`` sia davvero in primo piano."""
    if not hwnd:
        return False
    target = int(hwnd)
    for idx in range(max(1, attempts)):
        try:
            if int(user32.GetForegroundWindow() or 0) == target:
                return True
        except Exception:
            return False
        if idx + 1 < attempts:
            time.sleep(delay_s)
    return False


def normalize_ps_json_list(raw: str) -> list[dict[str, Any]]:
    """Normalizza output JSON di PowerShell in una lista di dict (gestisce BOM e oggetto singolo)."""
    cleaned = (raw or "").lstrip("\ufeff").strip()
    if not cleaned:
        return []
    try:
        parsed = json.loads(cleaned)
    except (ValueError, TypeError):
        return []
    if isinstance(parsed, dict):
        return [parsed]
    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, dict)]
    return []


def normalize_ps_json_object(raw: str) -> dict[str, Any]:
    """Decodifica un oggetto JSON da PowerShell rimuovendo eventuale BOM UTF-8."""
    cleaned = (raw or "").lstrip("\ufeff").strip()
    if not cleaned:
        return {}
    try:
        parsed = json.loads(cleaned)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def run_powershell_utf8(
    ps_bin: str,
    script: str,
    *,
    env: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> subprocess.CompletedProcess[str]:
    """Esegue PowerShell senza ``shell=True`` forzando encoding UTF-8 per input/output (fix locale IT)."""
    full_script = _PS_UTF8_PREFIX + script
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "check": False,
        "shell": False,
    }
    if env is not None:
        kwargs["env"] = env
    return subprocess.run(
        [ps_bin, "-NoProfile", "-NonInteractive", "-Command", full_script],
        **kwargs,
    )
