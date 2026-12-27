"""Adattatore Windows UI Automation protetto e con stato reale di disponibilità (JARVIS v0.4.0 F3)."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Mapping
from typing import Any

from app.tools.base import ToolAdapter, ToolAvailability, ToolContext, ToolExecutionError, ToolResult, ToolSpec


class WindowsUiAutomationTool(ToolAdapter):
    """Espone lettura finestre e azioni UI controllate esclusivamente su Windows 11 (HIGH)."""

    def __init__(self) -> None:
        self._spec = ToolSpec(
            name="os.ui_automation",
            title="Automazione UI Windows",
            description="Elenca finestre attive o interagisce con l'interfaccia Windows (sempre HIGH, no UAC bypass).",
            category="os",
            read_only=False,
            idempotent=False,
            platform="windows",
            parameters_schema={
                "type": "object",
                "required": ["action"],
                "properties": {
                    "action": {"type": "string", "enum": ["list_windows", "active_window", "focus_window"]},
                    "title": {"type": "string"},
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
        return ToolAvailability(available=True, reason="Windows UI Automation disponibile tramite user32.", platform="windows")

    def validate_args(self, args: Mapping[str, Any]) -> None:
        action = str(args.get("action") or "").strip().lower()
        if action not in {"list_windows", "active_window", "focus_window"}:
            raise ToolExecutionError("Azione UI non valida. Usa: list_windows, active_window, focus_window.", code="invalid_action")
        if action == "focus_window" and not str(args.get("title") or "").strip():
            raise ToolExecutionError("Parametro 'title' obbligatorio per focus_window.", code="missing_arg")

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
        title_filter = str(args.get("title") or "").strip().lower()

        def _run() -> dict[str, Any]:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            windows: list[dict[str, Any]] = []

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

            match = next((w for w in windows if title_filter in w["title"].lower()), None)
            if match is None:
                raise ToolExecutionError(f"Nessuna finestra visibile trovata per '{title_filter}'.", code="window_not_found")
            user32.SetForegroundWindow(match["hwnd"])
            return {"action": action, "focused": match}

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"UI Automation ({action}) completata", data=data)
