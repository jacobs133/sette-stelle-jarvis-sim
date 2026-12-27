"""Adattatore PowerShell non-amministrativo con blocco pattern pericolosi (JARVIS v0.4.0 F3).

Regole di sicurezza vincolanti:
- SEMPRE classificato ``HIGH`` dal Permission Manager (mai allow_always, mai voce/agente).
- Nessuna elevazione amministrativa automatica e nessun bypass UAC.
- Nessun ``shell=True``: invocazione diretta di ``pwsh`` o ``powershell.exe`` con argomenti espliciti.
- Blocco preventivo di cmdlet distruttivi o di download/esecuzione remota arbitraria.
- Timeout rigoroso e registrazione nel ``KillSwitchController`` per terminazione ad albero.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from typing import Any

from app.tools.base import ToolAdapter, ToolAvailability, ToolContext, ToolExecutionError, ToolResult, ToolSpec
from app.tools.lifecycle import KillSwitchController, terminate_process_tree

_BLOCKED_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:^|\s)-verb\s+runas\b", re.IGNORECASE), "Elevazione amministrativa (RunAs) bloccata."),
    (re.compile(r"\binvoke-expression\b|\biex\b", re.IGNORECASE), "Esecuzione dinamica Invoke-Expression/iex bloccata."),
    (re.compile(r"downloadstring|downloadfile|net\.webclient", re.IGNORECASE), "Download ed esecuzione remota bloccati."),
    (re.compile(r"\bbcdedit\b|\bvssadmin\b|\bdiskpart\b|\bformat-volume\b", re.IGNORECASE), "Comando di sistema distruttivo bloccato."),
    (re.compile(r"\bstop-computer\b|\brestart-computer\b|\bshutdown\b", re.IGNORECASE), "Arresto o riavvio del sistema bloccato."),
    (re.compile(r"reg\s+(delete|add)\s+hklm", re.IGNORECASE), "Modifica del registro di sistema HKLM bloccata."),
    (re.compile(r"set-executionpolicy\s+bypass|executionpolicy\s+bypass", re.IGNORECASE), "Bypass ExecutionPolicy bloccato."),
    (re.compile(r"remove-item\s+.*-recurse\s+[a-z]:\\?\s*$", re.IGNORECASE), "Eliminazione ricorsiva della root del disco bloccata."),
    (re.compile(r"rm\s+-rf\s+/\s*$", re.IGNORECASE), "Eliminazione ricorsiva della root bloccata."),
)


def detect_powershell_binary() -> str | None:
    if sys.platform == "win32":
        return shutil.which("pwsh") or shutil.which("powershell.exe") or shutil.which("powershell")
    return shutil.which("pwsh")


def check_command_safety(command: str) -> str | None:
    for pattern, reason in _BLOCKED_PATTERNS:
        if pattern.search(command):
            return reason
    return None


class PowerShellTool(ToolAdapter):
    def __init__(self, kill_switch: KillSwitchController) -> None:
        self._kill_switch = kill_switch
        self._spec = ToolSpec(
            name="os.powershell",
            title="Esegui PowerShell",
            description="Esegue uno script PowerShell non-amministrativo (sempre HIGH, anti-UAC-bypass, timeout).",
            category="shell",
            read_only=False,
            idempotent=False,
            default_timeout_s=20.0,
            produces_taint=("tool_output",),
            platform="windows" if sys.platform == "win32" else "pwsh",
            parameters_schema={"type": "object", "required": ["command"], "properties": {"command": {"type": "string"}, "timeout_s": {"type": "number"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def availability(self) -> ToolAvailability:
        binary = detect_powershell_binary()
        if binary:
            return ToolAvailability(available=True, reason=f"Rilevato {binary}", platform=sys.platform)
        return ToolAvailability(
            available=False,
            reason="PowerShell (pwsh o powershell.exe) non è installato in questo ambiente.",
            platform="windows",
        )

    def validate_args(self, args: Mapping[str, Any]) -> None:
        cmd = args.get("command")
        if not isinstance(cmd, str) or not cmd.strip():
            raise ToolExecutionError("Parametro 'command' obbligatorio.", code="missing_arg")
        if len(cmd) > 4000:
            raise ToolExecutionError("Comando troppo lungo (max 4000 caratteri).", code="command_too_long")
        blocked_reason = check_command_safety(cmd)
        if blocked_reason:
            raise ToolExecutionError(blocked_reason, code="dangerous_command_blocked")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        binary = detect_powershell_binary()
        if not binary:
            return ToolResult(ok=False, tool_name=self.spec.name, status="unavailable", summary="PowerShell non disponibile.", error="Installa PowerShell o esegui su Windows 11.", error_code="powershell_missing")

        cmd = str(args["command"]).strip()
        popen_args = [binary, "-NoProfile", "-NonInteractive", "-Command", cmd]
        kwargs: dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "shell": False,
        }
        if sys.platform != "win32":
            kwargs["start_new_session"] = True
        else:
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

        def _run() -> dict[str, Any]:
            proc = subprocess.Popen(popen_args, **kwargs)
            self._kill_switch.register_subprocess(proc)
            try:
                stdout, stderr = proc.communicate(timeout=ctx.timeout_s)
                return {
                    "exit_code": int(proc.returncode or 0),
                    "stdout": (stdout or "")[:16000],
                    "stderr": (stderr or "")[:8000],
                }
            except subprocess.TimeoutExpired:
                terminate_process_tree(proc)
                raise ToolExecutionError(f"Timeout PowerShell dopo {ctx.timeout_s:.1f}s.", code="powershell_timeout")
            finally:
                self._kill_switch.unregister_subprocess(proc)

        data = await asyncio.to_thread(_run)
        ok = data["exit_code"] == 0
        return ToolResult(
            ok=ok,
            tool_name=self.spec.name,
            status="succeeded" if ok else "failed",
            summary=f"PowerShell exit code {data['exit_code']}",
            data=data,
            error=data["stderr"].strip()[:400] if not ok and data["stderr"] else None,
            tainted=True,
            taint_sources=("tool_output",),
        )
