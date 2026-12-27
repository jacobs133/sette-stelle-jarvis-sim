"""Global Kill Switch controller per JARVIS v0.4.0 (F3).

Ferma entro <2 secondi:
- task e agenti autonomi attivi,
- subprocess figli registrati (albero completo su Windows via taskkill /T /F),
- sessioni browser isolate,
- cattura vocale e wake-word,
- richieste AI in corso e job in background.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from app.events.bus import EventBus
from app.security.audit import AuditService

KillHook = Callable[[str], Any]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def terminate_process_tree(proc: subprocess.Popen[Any] | asyncio.subprocess.Process) -> bool:
    """Termina un processo figlio e l'intero suo albero senza shell injection."""
    pid = getattr(proc, "pid", None)
    if pid is None or pid <= 0 or pid == os.getpid():
        return False
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(int(pid))],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=1.5,
                check=False,
            )
            return True
        try:
            os.killpg(os.getpgid(int(pid)), signal.SIGTERM)
        except (OSError, ProcessLookupError, PermissionError):
            proc.terminate()
        return True
    except Exception:
        try:
            proc.kill()
            return True
        except Exception:
            return False


class KillSwitchController:
    """Interruttore di emergenza globale thread-safe e async-aware."""

    def __init__(
        self,
        *,
        audit: AuditService | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        self._audit = audit
        self._event_bus = event_bus
        self._lock = threading.RLock()
        self._active = False
        self._reason: str | None = None
        self._triggered_at: str | None = None
        self._triggered_by: str | None = None
        self._last_results: dict[str, Any] = {}
        self._hooks: dict[str, KillHook] = {}
        self._subprocesses: dict[int, subprocess.Popen[Any] | asyncio.subprocess.Process] = {}
        self._cancel_events: set[asyncio.Event] = set()

    def attach_services(
        self,
        *,
        audit: AuditService | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        with self._lock:
            if audit is not None:
                self._audit = audit
            if event_bus is not None:
                self._event_bus = event_bus

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def register_hook(self, name: str, callback: KillHook) -> None:
        with self._lock:
            self._hooks[name.strip()] = callback

    def unregister_hook(self, name: str) -> None:
        with self._lock:
            self._hooks.pop(name.strip(), None)

    def register_subprocess(self, proc: subprocess.Popen[Any] | asyncio.subprocess.Process) -> None:
        pid = getattr(proc, "pid", None)
        if pid is None or pid <= 0:
            return
        with self._lock:
            self._subprocesses[int(pid)] = proc
            if self._active:
                terminate_process_tree(proc)

    def unregister_subprocess(self, proc: subprocess.Popen[Any] | asyncio.subprocess.Process) -> None:
        pid = getattr(proc, "pid", None)
        if pid is None:
            return
        with self._lock:
            self._subprocesses.pop(int(pid), None)

    def create_cancel_event(self) -> asyncio.Event:
        ev = asyncio.Event()
        with self._lock:
            if self._active:
                ev.set()
            else:
                self._cancel_events.add(ev)
        return ev

    def release_cancel_event(self, ev: asyncio.Event) -> None:
        with self._lock:
            self._cancel_events.discard(ev)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active": self._active,
                "reason": self._reason,
                "triggered_at": self._triggered_at,
                "triggered_by": self._triggered_by,
                "registered_hooks": sorted(self._hooks.keys()),
                "active_subprocesses": len(self._subprocesses),
                "last_results": dict(self._last_results),
            }

    async def trigger(self, *, reason: str = "Arresto di emergenza richiesto dall'utente", actor: str = "user_ui") -> dict[str, Any]:
        """Attiva il Kill Switch globale e arresta hook + subprocess entro 2 secondi."""
        started = time.perf_counter()
        clean_reason = (reason or "Arresto di emergenza").strip()[:300]
        now = _utc_now_iso()

        with self._lock:
            self._active = True
            self._reason = clean_reason
            self._triggered_at = now
            self._triggered_by = actor.strip() or "user_ui"
            cancel_events = list(self._cancel_events)
            hooks = list(self._hooks.items())
            procs = list(self._subprocesses.values())
            self._subprocesses.clear()

        for ev in cancel_events:
            ev.set()

        killed_procs = 0
        for proc in procs:
            if terminate_process_tree(proc):
                killed_procs += 1

        hook_results: dict[str, str] = {}

        async def _run_hook(name: str, cb: KillHook) -> None:
            try:
                res = cb(clean_reason)
                if inspect.isawaitable(res):
                    await res
                hook_results[name] = "stopped"
            except Exception as exc:
                hook_results[name] = f"error:{type(exc).__name__}"

        if hooks:
            tasks = [asyncio.create_task(_run_hook(name, cb)) for name, cb in hooks]
            done, pending = await asyncio.wait(tasks, timeout=1.8)
            for t in pending:
                t.cancel()
            if pending:
                for name, _ in hooks:
                    hook_results.setdefault(name, "timeout")
            _ = done

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        summary = {
            "active": True,
            "reason": clean_reason,
            "triggered_at": now,
            "triggered_by": actor.strip() or "user_ui",
            "killed_subprocesses": killed_procs,
            "cancelled_events": len(cancel_events),
            "hooks": hook_results,
            "elapsed_ms": elapsed_ms,
        }
        with self._lock:
            self._last_results = summary

        if self._audit is not None:
            self._audit.record(
                event_type="system.kill_switch_triggered",
                outcome="stopped",
                actor=actor,
                severity="critical",
                target_summary="kill_switch:global",
                metadata={
                    "reason": clean_reason,
                    "killed_subprocesses": killed_procs,
                    "hooks": hook_results,
                    "elapsed_ms": elapsed_ms,
                },
            )
        if self._event_bus is not None:
            self._event_bus.publish("system.kill_switch", summary)
        return summary

    def reset(self, *, actor: str = "user_ui") -> dict[str, Any]:
        """Disattiva il Kill Switch solo su azione esplicita dell'utente via UI."""
        if actor != "user_ui":
            if self._audit is not None:
                self._audit.record(
                    event_type="permission.violation",
                    outcome="denied",
                    actor=actor,
                    severity="critical",
                    target_summary="kill_switch:reset",
                    metadata={"reason": "only_user_ui_can_reset_kill_switch"},
                )
            raise PermissionError("Solo l'utente tramite interfaccia grafica può resettare il Kill Switch.")

        with self._lock:
            was_active = self._active
            self._active = False
            self._reason = None
            self._triggered_at = None
            self._triggered_by = None
            self._cancel_events.clear()

        if was_active:
            if self._audit is not None:
                self._audit.record(
                    event_type="system.kill_switch_reset",
                    outcome="ready",
                    actor=actor,
                    severity="warning",
                    target_summary="kill_switch:global",
                )
            if self._event_bus is not None:
                self._event_bus.publish("system.kill_switch", {"active": False, "reset_by": actor})
        return self.status()
