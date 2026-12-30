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
from app.tools.app_launcher import WindowsAppLauncher
from app.tools.base import ToolAdapter, ToolAvailability, ToolContext, ToolExecutionError, ToolResult, ToolSpec
from app.tools.lifecycle import KillSwitchController
from app.tools.win32_helpers import normalize_ps_json_list, run_powershell_utf8

_DEFAULT_LAUNCHER = WindowsAppLauncher()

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


class ListInstalledAppsTool(ToolAdapter):
    def __init__(self, launcher: WindowsAppLauncher | None = None) -> None:
        self._launcher = launcher or _DEFAULT_LAUNCHER
        self._spec = ToolSpec(
            name="os.list_apps",
            title="Applicazioni installate",
            description="Elenca le applicazioni realmente rilevate sul sistema (Win32, Start Menu, UWP, PATH).",
            category="os",
            read_only=True,
            idempotent=True,
            parameters_schema={
                "type": "object",
                "properties": {
                    "filter": {"type": "string"},
                    "limit": {"type": "integer"},
                    "refresh": {"type": "boolean"},
                },
            },
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        filt = str(args.get("filter") or "").strip().lower()
        limit = max(1, min(150, int(args.get("limit", 40))))
        refresh = bool(args.get("refresh", False))
        apps = await asyncio.to_thread(self._launcher.discover_apps, force_refresh=refresh)
        if filt:
            apps = [a for a in apps if filt in a.name.lower() or filt in a.id]
        shown = [a.to_dict() for a in apps[:limit]]
        return ToolResult(
            ok=True,
            tool_name=self.spec.name,
            status="succeeded",
            summary=f"{len(shown)} applicazioni trovate" + (f" (su {len(apps)})" if len(apps) > len(shown) else ""),
            data={"total": len(apps), "count": len(shown), "apps": shown},
        )


class ListWindowsTool(ToolAdapter):
    def __init__(self) -> None:
        self._spec = ToolSpec(
            name="os.list_windows",
            title="Finestre aperte",
            description="Elenca in sola lettura le finestre e applicazioni aperte dall'utente.",
            category="os",
            read_only=True,
            idempotent=True,
            parameters_schema={"type": "object", "properties": {"limit": {"type": "integer"}}},
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        limit = max(1, min(80, int(args.get("limit", 30))))

        def _run() -> dict[str, Any]:
            windows: list[dict[str, Any]] = []
            if sys.platform == "win32":
                ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
                if not ps:
                    raise ToolExecutionError("PowerShell non disponibile per leggere le finestre aperte.", code="powershell_missing")
                res = run_powershell_utf8(
                    ps,
                    "Get-Process | Where-Object { $_.MainWindowTitle } | Select-Object Id, ProcessName, MainWindowTitle | ConvertTo-Json -Compress",
                    timeout=6,
                )
                if res.returncode != 0:
                    raise ToolExecutionError(res.stderr.strip() or "Errore lettura finestre Windows.", code="list_windows_failed")
                for it in normalize_ps_json_list(res.stdout or ""):
                    windows.append(
                        {
                            "pid": int(it.get("Id") or 0),
                            "process": str(it.get("ProcessName") or ""),
                            "title": str(it.get("MainWindowTitle") or ""),
                        }
                    )
                return {"source": "powershell_non_admin", "count": len(windows[:limit]), "windows": windows[:limit]}

            # Fallback honest cross-platform via wmctrl se presente
            wmctrl = shutil.which("wmctrl")
            if wmctrl:
                res = subprocess.run([wmctrl, "-lp"], capture_output=True, text=True, timeout=4, check=False)
                if res.returncode == 0:
                    for line in (res.stdout or "").splitlines():
                        parts = line.split(None, 4)
                        if len(parts) >= 5:
                            windows.append({"pid": int(parts[2]) if parts[2].isdigit() else 0, "process": "", "title": parts[4]})
                    return {"source": "wmctrl", "count": len(windows[:limit]), "windows": windows[:limit]}
            raise ToolExecutionError(
                "Lettura delle finestre aperte disponibile su Windows 11 (o Linux con wmctrl).",
                code="list_windows_unavailable",
            )

        data = await asyncio.to_thread(_run)
        return ToolResult(
            ok=True,
            tool_name=self.spec.name,
            status="succeeded",
            summary=f"{data['count']} finestre aperte rilevate ({data['source']})",
            data=data,
        )


class OpenAppTool(ToolAdapter):
    def __init__(self, kill_switch: KillSwitchController, launcher: WindowsAppLauncher | None = None) -> None:
        self._kill_switch = kill_switch
        self._launcher = launcher or _DEFAULT_LAUNCHER
        self._spec = ToolSpec(
            name="os.open_app",
            title="Avvia applicazione",
            description="Avvia un'applicazione installata sul PC scoperta dal Windows App Launcher (senza elevazione).",
            category="os",
            read_only=False,
            idempotent=False,
            parameters_schema={
                "type": "object",
                "required": ["app"],
                "properties": {
                    "app": {"type": "string"},
                    "focus_existing": {"type": "boolean"},
                },
            },
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def validate_args(self, args: Mapping[str, Any]) -> None:
        app = str(args.get("app") or "").strip()
        if not app:
            raise ToolExecutionError("Parametro 'app' obbligatorio.", code="missing_arg")
        if len(app) > 120 or any(ch in app for ch in ("\x00", ";", "|", "&", "`", "$")):
            raise ToolExecutionError("Nome applicazione non valido.", code="invalid_app_name")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        query = str(args["app"]).strip()
        focus_existing = bool(args.get("focus_existing", True))
        if focus_existing and hasattr(self._launcher, "focus_or_launch"):
            result = await asyncio.to_thread(self._launcher.focus_or_launch, query, kill_switch=self._kill_switch)
        else:
            result = await asyncio.to_thread(self._launcher.launch, query, kill_switch=self._kill_switch)
        if not result.get("ok"):
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status=str(result.get("status") or "unavailable"),
                summary=str(result.get("error") or f"Applicazione '{query}' non avviata."),
                error=str(result.get("error") or "app_launch_failed"),
                error_code=str(result.get("error_code") or "app_launch_failed"),
                data={
                    "suggestions": result.get("suggestions") or [],
                    "attempts": result.get("attempts") or [],
                },
            )
        app_info = result.get("app") or {}
        label = str(app_info.get("name") or query)
        focused = bool(result.get("focused_existing"))
        already = bool(result.get("already_running"))
        pid = result.get("pid")
        method = str(result.get("method") or app_info.get("source") or "")
        window_title = str(result.get("window_title") or "")
        fallback_used = bool(result.get("fallback_used"))
        verified = bool(result.get("verified", focused))
        if focused:
            details = f"Portata in primo piano '{label}'"
            if window_title:
                details += f" (finestra: '{window_title}')"
        else:
            details = f"Avviata '{label}'"
        if pid:
            details += f" (PID {pid})"
        if method and not focused:
            details += f" · metodo {method}"
        if fallback_used:
            details += " · fallback automatico usato"
        if already and not focused:
            details += " · era già in esecuzione"
        if not verified:
            details += " · verifica processo non confermata"
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status="partially_completed",
                summary=details,
                error=f"Avvio di '{label}' richiesto ma non confermato tramite PID o finestra attiva.",
                error_code="launch_unverified",
                data=result,
            )
        return ToolResult(
            ok=True,
            tool_name=self.spec.name,
            status="succeeded",
            summary=details,
            data=result,
        )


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
        if len(app) > 100 or any(ch in app for ch in ("\x00", ";", "|", "&", "`", "$", "/", "\\")):
            raise ToolExecutionError("Nome applicazione non valido.", code="invalid_app_name")
        if app in _PROTECTED_PROCESS_NAMES or f"{app}.exe" in _PROTECTED_PROCESS_NAMES:
            raise ToolExecutionError("Impossibile chiudere un processo protetto di sistema.", code="protected_process")

    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        app = str(args["app"]).strip().lower()
        clean_name = app.removesuffix(".exe")

        def _run() -> dict[str, Any]:
            closed = 0
            try:
                import psutil

                for p in psutil.process_iter(["pid", "name"]):
                    try:
                        pname = str(p.info.get("name") or "").lower()
                        if pname == clean_name or pname == f"{clean_name}.exe":
                            if int(p.info["pid"]) != os.getpid():
                                p.terminate()
                                closed += 1
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                return {"app": app, "closed_count": closed, "source": "psutil"}
            except Exception:
                if sys.platform == "win32":
                    img = f"{clean_name}.exe"
                    if img in _PROTECTED_PROCESS_NAMES:
                        raise ToolExecutionError("Processo critico protetto.", code="protected_process")
                    # Chiusura gentile prima di /F, senza shell=True
                    list_res = subprocess.run(
                        ["tasklist", "/FI", f"IMAGENAME eq {img}", "/FO", "CSV", "/NH"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=4,
                        check=False,
                    )
                    matched_pids: list[int] = []
                    for line in (list_res.stdout or "").splitlines():
                        parts = [part.strip('"') for part in line.split('","')]
                        if len(parts) >= 2 and parts[0].lower() == img:
                            try:
                                pid_val = int(parts[1])
                                if pid_val != os.getpid() and pid_val > 4:
                                    matched_pids.append(pid_val)
                            except ValueError:
                                continue
                    for pid_val in matched_pids:
                        kill_res = subprocess.run(
                            ["taskkill", "/PID", str(pid_val)],
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=5,
                            check=False,
                        )
                        if kill_res.returncode == 0:
                            closed += 1
                    return {"app": app, "closed_count": closed, "matched_pids": matched_pids, "source": "taskkill"}
                raise ToolExecutionError("psutil non disponibile per chiusura app su questa piattaforma.", code="psutil_missing")

        data = await asyncio.to_thread(_run)
        if data["closed_count"] == 0:
            return ToolResult(
                ok=False,
                tool_name=self.spec.name,
                status="failed",
                summary=f"Nessun processo attivo trovato o chiuso per '{app}'.",
                error=f"Nessuna istanza attiva di '{app}' trovata da chiudere.",
                error_code="process_not_found",
                data=data,
            )
        return ToolResult(
            ok=True,
            tool_name=self.spec.name,
            status="succeeded",
            summary=f"Inviata chiusura a {data['closed_count']} processi di '{app}'",
            data=data,
        )


def build_system_tools(
    hardware_monitor: LocalHardwareMonitor,
    kill_switch: KillSwitchController,
    launcher: WindowsAppLauncher | None = None,
) -> list[ToolAdapter]:
    active_launcher = launcher or WindowsAppLauncher()
    return [
        SystemReadTool(hardware_monitor),
        ProcessListTool(),
        ProcessKillTool(),
        ListInstalledAppsTool(active_launcher),
        ListWindowsTool(),
        OpenAppTool(kill_switch, active_launcher),
        CloseAppTool(),
    ]
