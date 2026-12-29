"""Adattatore Windows UI Automation protetto e con stato reale di disponibilità (JARVIS v0.4.0 F3)."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Mapping
from typing import Any

from app.tools.base import ToolAdapter, ToolAvailability, ToolContext, ToolExecutionError, ToolResult, ToolSpec
from app.tools.computer_perception import ComputerPerceptionEngine

_ALLOWED_UIA_ACTIONS = frozenset(
    {
        "list_windows",
        "active_window",
        "focus_window",
        "restore_window",
        "minimize_window",
        "maximize_window",
        "snap_window",
        "move_to_monitor",
        "list_ui_elements",
        "click_element",
        "get_bounds",
        "focus_element",
        "set_value",
        "perception_snapshot",
    }
)

_SNAP_POSITIONS = frozenset({"left", "right", "top", "bottom", "maximize", "restore"})


class WindowsUiAutomationTool(ToolAdapter):
    """Espone gestione finestre ed elementi UI semantici su Windows 11 (HIGH, no UAC bypass)."""

    def __init__(self, perception_engine: ComputerPerceptionEngine | None = None) -> None:
        self._perception = perception_engine or ComputerPerceptionEngine()
        self._spec = ToolSpec(
            name="os.ui_automation",
            title="Automazione UI Windows",
            description="Elenca finestre, ripristina/minimizza/massimizza, cattura snapshot UIA con coordinate/stato, legge/imposta campi e clicca pulsanti su Windows 11 (sempre HIGH, no UAC bypass).",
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
                        "enum": sorted(_ALLOWED_UIA_ACTIONS),
                    },
                    "title": {"type": "string"},
                    "element_name": {"type": "string"},
                    "control_type": {"type": "string"},
                    "value": {"type": "string"},
                    "position": {"type": "string", "enum": sorted(_SNAP_POSITIONS)},
                    "monitor_index": {"type": "integer"},
                    "max_elements": {"type": "integer"},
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
                reason="Windows UI Automation è disponibile solo su Windows 11.",
                platform="windows",
            )
        return ToolAvailability(
            available=True,
            reason="Windows UI Automation disponibile tramite user32 e System.Windows.Automation non-admin.",
            platform="windows",
        )

    def validate_args(self, args: Mapping[str, Any]) -> None:
        action = str(args.get("action") or "").strip().lower()
        if action not in _ALLOWED_UIA_ACTIONS:
            raise ToolExecutionError(f"Azione UI non valida: {action}.", code="invalid_action")
        if action in {"focus_window", "restore_window", "minimize_window", "maximize_window", "snap_window", "move_to_monitor"} and not str(args.get("title") or "").strip():
            raise ToolExecutionError(f"Parametro 'title' obbligatorio per {action}.", code="missing_arg")
        if action == "snap_window":
            pos = str(args.get("position") or "").strip().lower()
            if pos not in _SNAP_POSITIONS:
                raise ToolExecutionError(f"Posizione snap non valida: '{pos}'. Valori ammessi: {sorted(_SNAP_POSITIONS)}.", code="invalid_position")
        if action == "move_to_monitor":
            mon_idx = args.get("monitor_index")
            if mon_idx is None or int(mon_idx) < 0:
                raise ToolExecutionError("Parametro 'monitor_index' >= 0 obbligatorio per move_to_monitor.", code="invalid_monitor")
        if action in {"click_element", "get_bounds", "focus_element", "set_value"} and not str(args.get("element_name") or "").strip():
            raise ToolExecutionError(f"Parametro 'element_name' obbligatorio per {action}.", code="missing_arg")
        if action == "set_value":
            val = str(args.get("value") or "")
            if len(val) > 2000:
                raise ToolExecutionError("Parametro 'value' troppo lungo (max 2000 caratteri).", code="value_too_large")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status="unavailable",
                summary="Windows UI Automation non disponibile su questo sistema operativo.",
                error="Eseguire su Windows 11 per utilizzare os.ui_automation.",
                error_code="windows_only",
            )

        action = str(args["action"]).strip().lower()
        title_filter = str(args.get("title") or "").strip()
        element_name = str(args.get("element_name") or "").strip()
        control_type = str(args.get("control_type") or "").strip()
        set_value_text = str(args.get("value") or "")
        max_elements = max(10, min(120, int(args.get("max_elements") or 60)))

        if action == "perception_snapshot":
            res = await self._perception.capture(title_filter=title_filter, max_elements=max_elements)
            if not res.get("ok"):
                return ToolResult(
                    ok=False,
                    tool_name=self.spec.name,
                    status=str(res.get("status") or "unavailable"),
                    summary=str(res.get("reason") or "Snapshot percezione UI non disponibile."),
                    error=str(res.get("reason") or "perception_unavailable"),
                    error_code="perception_unavailable",
                )
            diff_summary = str((res.get("diff") or {}).get("summary") or "")
            return ToolResult(
                ok=True,
                tool_name=self.spec.name,
                status="succeeded",
                summary=f"Snapshot UI acquisito. {diff_summary}".strip(),
                data=res,
            )

        def _run_uia_ps() -> dict[str, Any]:
            import json
            import os
            import shutil
            import subprocess

            ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
            if not ps:
                raise ToolExecutionError("PowerShell non disponibile per UI Automation.", code="powershell_missing")
            env = {
                **os.environ,
                "JARVIS_UIA_ACTION": action,
                "JARVIS_UIA_TITLE": title_filter,
                "JARVIS_UIA_NAME": element_name,
                "JARVIS_UIA_TYPE": control_type,
                "JARVIS_UIA_VALUE": set_value_text,
                "JARVIS_UIA_MAX": str(max_elements),
            }
            script = r"""
Add-Type -AssemblyName UIAutomationClient | Out-Null
$root = [System.Windows.Automation.AutomationElement]::RootElement
$target = $null
if ($env:JARVIS_UIA_TITLE) {
  $wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
  foreach ($w in $wins) {
    if ($w.Current.Name -and $w.Current.Name.ToLower().Contains($env:JARVIS_UIA_TITLE.ToLower())) {
      $target = $w; break
    }
  }
} else {
  $target = [System.Windows.Automation.AutomationElement]::FocusedElement
}
if (-not $target) { throw "Finestra non trovata per UI Automation." }
$els = $target.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
if ($env:JARVIS_UIA_ACTION -eq "list_ui_elements") {
  $maxEl = [int]$env:JARVIS_UIA_MAX
  $out = @()
  foreach ($e in $els) {
    if ($out.Count -ge $maxEl) { break }
    $c = $e.Current
    $n = [string]$c.Name
    if ($n -or $c.AutomationId) {
      $r = $c.BoundingRectangle
      $bounds = $null
      if ($r -and -not [double]::IsInfinity($r.Left) -and $r.Width -gt 0 -and $r.Height -gt 0) {
        $bounds = @{ left = [int]$r.Left; top = [int]$r.Top; right = [int]($r.Left + $r.Width); bottom = [int]($r.Top + $r.Height); width = [int]$r.Width; height = [int]$r.Height }
      }
      $out += @{
        name = $n
        control_type = [string]$c.ControlType.ProgrammaticName
        automation_id = [string]$c.AutomationId
        enabled = [bool]$c.IsEnabled
        focused = [bool]$c.HasKeyboardFocus
        bounds = $bounds
      }
    }
  }
  @{ window = $target.Current.Name; count = $out.Count; elements = $out } | ConvertTo-Json -Compress -Depth 5
} else {
  $found = $null
  foreach ($e in $els) {
    if ($e.Current.Name -and $e.Current.Name.ToLower().Contains($env:JARVIS_UIA_NAME.ToLower())) {
      if (-not $env:JARVIS_UIA_TYPE -or $e.Current.ControlType.ProgrammaticName.ToLower().Contains($env:JARVIS_UIA_TYPE.ToLower())) {
        $found = $e; break
      }
    }
  }
  if (-not $found) { throw "Elemento UI non trovato: $($env:JARVIS_UIA_NAME)" }
  $r = $found.Current.BoundingRectangle
  $bounds = $null
  if ($r -and -not [double]::IsInfinity($r.Left) -and $r.Width -gt 0 -and $r.Height -gt 0) {
    $bounds = @{ left = [int]$r.Left; top = [int]$r.Top; right = [int]($r.Left + $r.Width); bottom = [int]($r.Top + $r.Height); width = [int]$r.Width; height = [int]$r.Height }
  }
  if ($env:JARVIS_UIA_ACTION -eq "get_bounds") {
    @{ found = $true; name = [string]$found.Current.Name; control_type = [string]$found.Current.ControlType.ProgrammaticName; enabled = [bool]$found.Current.IsEnabled; focused = [bool]$found.Current.HasKeyboardFocus; bounds = $bounds } | ConvertTo-Json -Compress -Depth 4
  } elseif ($env:JARVIS_UIA_ACTION -eq "focus_element") {
    $found.SetFocus()
    @{ focused = $true; name = [string]$found.Current.Name; bounds = $bounds } | ConvertTo-Json -Compress -Depth 4
  } elseif ($env:JARVIS_UIA_ACTION -eq "set_value") {
    $vp = $null
    if ($found.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
      $vp.SetValue([string]$env:JARVIS_UIA_VALUE)
      @{ updated = $true; method = "ValuePattern"; name = [string]$found.Current.Name } | ConvertTo-Json -Compress
    } else {
      throw "L'elemento non espone ValuePattern per impostare il testo."
    }
  } else {
    $pattern = $null
    if ($found.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
      $pattern.Invoke()
      @{ clicked = $true; method = "InvokePattern"; name = $found.Current.Name; bounds = $bounds } | ConvertTo-Json -Compress -Depth 4
    } elseif ($found.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
      $pattern.Select()
      @{ clicked = $true; method = "SelectionItemPattern"; name = $found.Current.Name; bounds = $bounds } | ConvertTo-Json -Compress -Depth 4
    } elseif ($found.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pattern)) {
      $pattern.Toggle()
      @{ clicked = $true; method = "TogglePattern"; name = $found.Current.Name; bounds = $bounds } | ConvertTo-Json -Compress -Depth 4
    } else {
      throw "L'elemento non espone un pattern Invoke/Select/Toggle accessibile."
    }
  }
}
"""
            res = subprocess.run(
                [ps, "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=10,
                env=env,
                check=False,
            )
            if res.returncode != 0:
                raise ToolExecutionError((res.stderr or res.stdout or "Errore UI Automation.").strip(), code="uia_failed")
            return json.loads((res.stdout or "{}").strip() or "{}")

        def _run() -> dict[str, Any]:
            if action in {"list_ui_elements", "click_element", "get_bounds", "focus_element", "set_value"}:
                return _run_uia_ps()

            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            windows: list[dict[str, Any]] = []
            title_low = title_filter.lower()

            if action == "active_window":
                hwnd = user32.GetForegroundWindow()
                buf = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, buf, 512)
                return {"action": action, "hwnd": int(hwnd), "title": buf.value}

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # type: ignore[attr-defined]
            def _enum(hwnd: int, _lparam: int) -> bool:
                if user32.IsWindowVisible(hwnd):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buf = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buf, length + 1)
                        t = buf.value.strip()
                        if t:
                            windows.append({"hwnd": int(hwnd), "title": t})
                return True

            user32.EnumWindows(_enum, 0)
            if action == "list_windows":
                return {"action": action, "count": len(windows[:50]), "windows": windows[:50]}

            match = next((w for w in windows if title_low in w["title"].lower()), None)
            if match is None:
                raise ToolExecutionError(f"Nessuna finestra visibile trovata per '{title_filter}'.", code="window_not_found")
            hwnd = match["hwnd"]
            SW_RESTORE, SW_MINIMIZE, SW_MAXIMIZE = 9, 6, 3
            SWP_NOZORDER = 0x0004
            SWP_SHOWWINDOW = 0x0040

            if action == "minimize_window":
                user32.ShowWindow(hwnd, SW_MINIMIZE)
            elif action == "maximize_window":
                user32.ShowWindow(hwnd, SW_MAXIMIZE)
            elif action == "snap_window":
                pos = str(args.get("position") or "").strip().lower()
                if pos == "maximize":
                    user32.ShowWindow(hwnd, SW_MAXIMIZE)
                    return {"action": action, "position": pos, "window": match}
                if pos == "restore":
                    user32.ShowWindow(hwnd, SW_RESTORE)
                    user32.SetForegroundWindow(hwnd)
                    return {"action": action, "position": pos, "window": match}
                # Area di lavoro del monitor corrente (supporta coordinate negative).
                work_x, work_y = 0, 0
                work_w = int(user32.GetSystemMetrics(0))
                work_h = int(user32.GetSystemMetrics(1))
                latest_snap = getattr(self._perception, "latest", None)
                monitors = getattr(latest_snap, "monitors", None) or []
                if monitors:
                    wa = monitors[0].get("work_area") or monitors[0]
                    work_x = int(wa.get("left", work_x))
                    work_y = int(wa.get("top", work_y))
                    work_w = int(wa.get("width", work_w))
                    work_h = int(wa.get("height", work_h))
                x, y, w, h = work_x, work_y, work_w, work_h
                if pos == "left":
                    w = work_w // 2
                elif pos == "right":
                    w = work_w // 2
                    x = work_x + w
                elif pos == "top":
                    h = work_h // 2
                elif pos == "bottom":
                    h = work_h // 2
                    y = work_y + h
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetWindowPos(hwnd, 0, x, y, w, h, SWP_NOZORDER | SWP_SHOWWINDOW)
                user32.SetForegroundWindow(hwnd)
                return {"action": action, "position": pos, "bounds": {"left": x, "top": y, "width": w, "height": h}, "window": match}
            elif action == "move_to_monitor":
                mon_idx = int(args["monitor_index"])
                monitors_list: list[dict[str, Any]] = []
                # Enumera i monitor reali via EnumDisplayMonitors (supporta coordinate negative).
                class _MONITORINFO(ctypes.Structure):
                    _fields_ = [
                        ("cbSize", wintypes.DWORD),
                        ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD),
                    ]

                @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)  # type: ignore[attr-defined]
                def _mon_enum(hmon: int, _hdc: int, _lprc: Any, _data: int) -> bool:
                    mi = _MONITORINFO()
                    mi.cbSize = ctypes.sizeof(_MONITORINFO)
                    if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                        wa = mi.rcWork
                        monitors_list.append(
                            {
                                "left": int(wa.left),
                                "top": int(wa.top),
                                "width": max(1, int(wa.right - wa.left)),
                                "height": max(1, int(wa.bottom - wa.top)),
                            }
                        )
                    return True

                user32.EnumDisplayMonitors(0, 0, _mon_enum, 0)
                if mon_idx >= len(monitors_list):
                    raise ToolExecutionError(
                        f"Monitor {mon_idx} non trovato (monitor rilevati: {len(monitors_list)}).",
                        code="monitor_not_found",
                    )
                target_mon = monitors_list[mon_idx]
                win_rect = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(win_rect))
                cur_w = max(200, min(target_mon["width"], int(win_rect.right - win_rect.left)))
                cur_h = max(150, min(target_mon["height"], int(win_rect.bottom - win_rect.top)))
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetWindowPos(
                    hwnd,
                    0,
                    target_mon["left"],
                    target_mon["top"],
                    cur_w,
                    cur_h,
                    SWP_NOZORDER | SWP_SHOWWINDOW,
                )
                user32.SetForegroundWindow(hwnd)
                return {
                    "action": action,
                    "monitor_index": mon_idx,
                    "bounds": {"left": target_mon["left"], "top": target_mon["top"], "width": cur_w, "height": cur_h},
                    "window": match,
                }
            elif action == "restore_window":
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetForegroundWindow(hwnd)
            else:
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetForegroundWindow(hwnd)
            return {"action": action, "window": match}

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"UI Automation ({action}) completata", data=data)
