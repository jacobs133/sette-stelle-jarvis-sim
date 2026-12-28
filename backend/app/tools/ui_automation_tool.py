"""Adattatore Windows UI Automation protetto e con stato reale di disponibilità (JARVIS v0.4.0 F3)."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Mapping
from typing import Any

from app.tools.base import ToolAdapter, ToolAvailability, ToolContext, ToolExecutionError, ToolResult, ToolSpec


class WindowsUiAutomationTool(ToolAdapter):
    """Espone gestione finestre ed elementi UI semantici su Windows 11 (HIGH, no UAC bypass)."""

    def __init__(self) -> None:
        self._spec = ToolSpec(
            name="os.ui_automation",
            title="Automazione UI Windows",
            description="Elenca finestre, ripristina/minimizza/massimizza, legge elementi UI e clicca pulsanti su Windows 11 (sempre HIGH, no UAC bypass).",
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
                        "enum": [
                            "list_windows",
                            "active_window",
                            "focus_window",
                            "restore_window",
                            "minimize_window",
                            "maximize_window",
                            "list_ui_elements",
                            "click_element",
                        ],
                    },
                    "title": {"type": "string"},
                    "element_name": {"type": "string"},
                    "control_type": {"type": "string"},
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
        allowed = {
            "list_windows",
            "active_window",
            "focus_window",
            "restore_window",
            "minimize_window",
            "maximize_window",
            "list_ui_elements",
            "click_element",
        }
        if action not in allowed:
            raise ToolExecutionError(f"Azione UI non valida: {action}.", code="invalid_action")
        if action in {"focus_window", "restore_window", "minimize_window", "maximize_window"} and not str(args.get("title") or "").strip():
            raise ToolExecutionError(f"Parametro 'title' obbligatorio per {action}.", code="missing_arg")
        if action == "click_element" and not str(args.get("element_name") or "").strip():
            raise ToolExecutionError("Parametro 'element_name' obbligatorio per click_element.", code="missing_arg")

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
if ($env:JARVIS_UIA_ACTION -eq "list_ui_elements") {
  $els = $target.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
  $out = @()
  foreach ($e in $els) {
    if ($out.Count -ge 60) { break }
    $n = $e.Current.Name
    if ($n) {
      $out += @{ name = $n; control_type = $e.Current.ControlType.ProgrammaticName; automation_id = $e.Current.AutomationId }
    }
  }
  @{ window = $target.Current.Name; count = $out.Count; elements = $out } | ConvertTo-Json -Compress -Depth 4
} else {
  $els = $target.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
  $found = $null
  foreach ($e in $els) {
    if ($e.Current.Name -and $e.Current.Name.ToLower().Contains($env:JARVIS_UIA_NAME.ToLower())) {
      if (-not $env:JARVIS_UIA_TYPE -or $e.Current.ControlType.ProgrammaticName.ToLower().Contains($env:JARVIS_UIA_TYPE.ToLower())) {
        $found = $e; break
      }
    }
  }
  if (-not $found) { throw "Elemento UI non trovato: $($env:JARVIS_UIA_NAME)" }
  $pattern = $null
  if ($found.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
    $pattern.Invoke()
    @{ clicked = $true; method = "InvokePattern"; name = $found.Current.Name } | ConvertTo-Json -Compress
  } elseif ($found.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
    $pattern.Select()
    @{ clicked = $true; method = "SelectionItemPattern"; name = $found.Current.Name } | ConvertTo-Json -Compress
  } else {
    throw "L'elemento non espone un pattern Invoke/Select accessibile."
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
            if action in {"list_ui_elements", "click_element"}:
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
            if action == "minimize_window":
                user32.ShowWindow(hwnd, SW_MINIMIZE)
            elif action == "maximize_window":
                user32.ShowWindow(hwnd, SW_MAXIMIZE)
            elif action == "restore_window":
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetForegroundWindow(hwnd)
            else:
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetForegroundWindow(hwnd)
            return {"action": action, "window": match}

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"UI Automation ({action}) completata", data=data)
