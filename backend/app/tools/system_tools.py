"""Adattatori di sistema, processi e apertura app controllata (JARVIS v0.4.0 F3)."""

from __future__ import annotations

import asyncio
import os
import platform
import shutil
import signal
import subprocess
import sys
from collections.abc import Mapping
from typing import Any

from app.routing.hardware import LocalHardwareMonitor
from app.tools.base import ToolAdapter, ToolAvailability, ToolContext, ToolExecutionError, ToolResult, ToolSpec
from app.tools.lifecycle import KillSwitchController

_SAFE_APPS_WINDOWS: dict[str, list[str]] = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "explorer": ["explorer.exe"],
    "paint": ["mspaint.exe"],
    "vscode": ["code"],
}
_SAFE_APPS_POSIX: dict[str, list[str]] = {
    "vscode": ["code"],
    "terminal": ["x-terminal-emulator"],
}

_PROTECTED_PROCESS_NAMES = frozenset(
    {
        "system",
        "smss.exe",
        "csrss.exe",
        "wininit.exe",
        "services.exe",
        "lsass.exe",
        "winlogon.exe",
        "explorer.exe",
        "systemd",
        "init",
    }
)


class SystemReadTool(ToolAdapter):
    def __init__(self, hardware_monitor: LocalHardwareMonitor) -> None:
        self._hw = hardware_monitor
        self._spec = ToolSpec(
            name="system.read",
            title="Stato sistema",
            description="Legge CPU, RAM, GPU/VRAM e informazioni OS reali.",
            category="system",
            read_only=True,
            idempotent=True,
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        snap = await asyncio.to_thread(self._hw.snapshot)
        data = {
            "platform": sys.platform,
            "os": platform.platform(),
            "python": platform.python_version(),
            "cpu_percent": snap.cpu_percent,
            "ram_total_gb": snap.ram_total_gb,
            "ram_available_gb": snap.ram_available_gb,
            "gpu_name": snap.gpu_name,
            "gpu_percent": snap.gpu_percent,
            "vram_total_gb": snap.vram_total_gb,
            "vram_used_gb": snap.vram_used_gb,
            "vram_available_gb": snap.vram_available_gb,
        }
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"OS {platform.system()} · RAM disp. {snap.ram_available_gb or 'n/d'} GB", data=data)


class ProcessListTool(ToolAdapter):
    def __init__(self) -> None:
        self._spec = ToolSpec(
            name="system.process_list",
            title="Elenco processi",
            description="Elenca i processi locali attivi ordinati per memoria/CPU.",
            category="system",
            read_only=True,
            idempotent=True,
            parameters_schema={"type": "object", "properties": {"limit": {"type": "integer"}, "filter": {"type": "string"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def availability(self) -> ToolAvailability:
        try:
            import psutil  # noqa: F401
            return ToolAvailability(available=True)
        except Exception:
            if sys.platform.startswith("linux") and os.path.isdir("/proc"):
                return ToolAvailability(available=True, reason="Fallback /proc (psutil non installato).")
            return ToolAvailability(available=False, reason="psutil non installato su questa piattaforma.")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        limit = max(1, min(100, int(args.get("limit", 30))))
        filt = str(args.get("filter") or "").strip().lower()

        def _run() -> dict[str, Any]:
            procs: list[dict[str, Any]] = []
            try:
                import psutil

                for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info", "status"]):
                    try:
                        info = p.info
                        name = str(info.get("name") or "")
                        if filt and filt not in name.lower():
                            continue
                        mem = info.get("memory_info")
                        rss_mb = round((mem.rss / (1024 * 1024)), 1) if mem else 0.0
                        procs.append(
                            {
                                "pid": int(info["pid"]),
                                "name": name,
                                "cpu_percent": round(float(info.get("cpu_percent") or 0.0), 1),
                                "memory_mb": rss_mb,
                                "status": str(info.get("status") or ""),
                            }
                        )
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                procs.sort(key=lambda x: x["memory_mb"], reverse=True)
                return {"source": "psutil", "count": len(procs[:limit]), "processes": procs[:limit]}
            except Exception:
                # Fallback reale Linux via /proc senza dati simulati
                if sys.platform.startswith("linux") and os.path.isdir("/proc"):
                    for entry in os.listdir("/proc"):
                        if not entry.isdigit():
                            continue
                        try:
                            with open(f"/proc/{entry}/comm", encoding="utf-8", errors="ignore") as fh:
                                name = fh.read().strip()
                            if filt and filt not in name.lower():
                                continue
                            procs.append({"pid": int(entry), "name": name, "cpu_percent": None, "memory_mb": None, "status": "running"})
                        except OSError:
                            continue
                    return {"source": "procfs", "count": len(procs[:limit]), "processes": procs[:limit]}
                raise ToolExecutionError("Impossibile leggere i processi locali: psutil non disponibile.", code="psutil_missing")

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"{data['count']} processi rilevati ({data['source']})", data=data)


class ProcessKillTool(ToolAdapter):
    def __init__(self) -> None:
        self._spec = ToolSpec(
            name="system.process_kill",
            title="Termina processo",
            description="Termina un processo locale per PID (sempre HIGH, processi di sistema protetti).",
            category="system",
            read_only=False,
            idempotent=False,
            parameters_schema={"type": "object", "required": ["pid"], "properties": {"pid": {"type": "integer"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        pid = args.get("pid")
        if not isinstance(pid, int) or pid <= 4:
            raise ToolExecutionError("PID non valido o protetto.", code="invalid_pid")
        if pid == os.getpid():
            raise ToolExecutionError("Non è consentito terminare il backend JARVIS stesso.", code="self_kill_blocked")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        pid = int(args["pid"])

        def _run() -> dict[str, Any]:
            try:
                import psutil

                proc = psutil.Process(pid)
                pname = (proc.name() or "").lower()
                if pname in _PROTECTED_PROCESS_NAMES:
                    raise ToolExecutionError(f"Processo critico di sistema protetto ({pname}).", code="protected_process")
                proc.terminate()
                return {"pid": pid, "name": pname, "terminated": True}
            except ToolExecutionError:
                raise
            except Exception:
                if sys.platform != "win32":
                    os.kill(pid, signal.SIGTERM)
                    return {"pid": pid, "terminated": True}
                res = subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, text=True, timeout=5, check=False)
                if res.returncode != 0:
                    raise ToolExecutionError(res.stderr.strip() or f"Impossibile terminare PID {pid}.", code="kill_failed")
                return {"pid": pid, "terminated": True}

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Terminato PID {pid}", data=data)


class OpenAppTool(ToolAdapter):
    def __init__(self, kill_switch: KillSwitchController) -> None:
        self._kill_switch = kill_switch
        self._spec = ToolSpec(
            name="os.open_app",
            title="Avvia applicazione",
            description="Avvia un'applicazione presente nella allowlist locale (senza elevazione).",
            category="os",
            read_only=False,
            idempotent=False,
            parameters_schema={"type": "object", "required": ["app"], "properties": {"app": {"type": "string"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def _allowed_map(self) -> dict[str, list[str]]:
        return _SAFE_APPS_WINDOWS if sys.platform == "win32" else _SAFE_APPS_POSIX

    def validate_args(self, args: Mapping[str, Any]) -> None:
        app = str(args.get("app") or "").strip().lower()
        if not app:
            raise ToolExecutionError("Parametro 'app' obbligatorio.", code="missing_arg")
        if app not in self._allowed_map():
            allowed = ", ".join(sorted(self._allowed_map().keys()))
            raise ToolExecutionError(f"Applicazione non in allowlist. Consentite: {allowed}", code="app_not_allowlisted")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        app = str(args["app"]).strip().lower()
        cmd = self._allowed_map()[app]
        resolved = shutil.which(cmd[0])
        if not resolved:
            return ToolResult(ok=False, tool_name=self.spec.name, status="unavailable", summary=f"Applicazione '{app}' non trovata sul sistema.", error=f"Eseguibile '{cmd[0]}' assente.", error_code="app_missing")
        proc = subprocess.Popen([resolved, *cmd[1:]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
        self._kill_switch.register_subprocess(proc)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Avviata '{app}' (PID {proc.pid})", data={"app": app, "pid": proc.pid})


class CloseAppTool(ToolAdapter):
    def __init__(self) -> None:
        self._spec = ToolSpec(
            name="os.close_app",
            title="Chiudi applicazione",
            description="Chiude un'applicazione locale per nome processo (sempre HIGH).",
            category="os",
            read_only=False,
            idempotent=False,
            parameters_schema={"type": "object", "required": ["app"], "properties": {"app": {"type": "string"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        app = str(args.get("app") or "").strip().lower()
        if not app:
            raise ToolExecutionError("Parametro 'app' obbligatorio.", code="missing_arg")
        if app in _PROTECTED_PROCESS_NAMES:
            raise ToolExecutionError("Impossibile chiudere un processo protetto di sistema.", code="protected_process")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        app = str(args["app"]).strip().lower()

        def _run() -> dict[str, Any]:
            closed = 0
            try:
                import psutil

                for p in psutil.process_iter(["pid", "name"]):
                    try:
                        pname = str(p.info.get("name") or "").lower()
                        if pname == app or pname == f"{app}.exe":
                            if int(p.info["pid"]) != os.getpid():
                                p.terminate()
                                closed += 1
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
            except Exception as exc:
                raise ToolExecutionError(f"psutil non disponibile per chiusura app: {exc}", code="psutil_missing")
            return {"app": app, "closed_count": closed}

        data = await asyncio.to_thread(_run)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary=f"Terminati {data['closed_count']} processi di '{app}'", data=data)


def build_system_tools(hardware_monitor: LocalHardwareMonitor, kill_switch: KillSwitchController) -> list[ToolAdapter]:
    return [
        SystemReadTool(hardware_monitor),
        ProcessListTool(),
        ProcessKillTool(),
        OpenAppTool(kill_switch),
        CloseAppTool(),
    ]
