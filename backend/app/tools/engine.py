"""Motore di esecuzione Tool sicuro con PermissionManager, Kill Switch e audit (JARVIS v0.4.0 F3)."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Mapping
from typing import Any

from app.events.bus import EventBus
from app.observability.tracing import record_trace_event
from app.ops_store.repository import NoOpOperationsStore, OperationsStore
from app.security.audit import AuditService
from app.security.auth import redact_secrets
from app.security.permissions import PermissionManager, PermissionRequest, resolve_operation_spec
from app.tools.base import ToolContext, ToolExecutionError, ToolResult
from app.tools.lifecycle import KillSwitchController
from app.tools.registry import ToolRegistry


def _redact_args(args: Mapping[str, Any]) -> dict[str, Any]:
    sensitive = {"password", "token", "secret", "api_key", "authorization", "private_key"}
    clean: dict[str, Any] = {}
    for k, v in args.items():
        ks = str(k)
        if ks.strip().lower() in sensitive:
            clean[ks] = "[REDACTED]"
        elif isinstance(v, str):
            clean[ks] = redact_secrets(v)[:500]
        elif isinstance(v, (int, float, bool)) or v is None:
            clean[ks] = v
        elif isinstance(v, list):
            clean[ks] = [redact_secrets(str(x))[:120] for x in v[:20]]
        else:
            clean[ks] = redact_secrets(str(v))[:200]
    return clean


class ToolExecutionEngine:
    """Orchestra validazione, permessi, timeout, cancellazione, persistenza e audit per ogni tool."""

    def __init__(
        self,
        *,
        registry: ToolRegistry,
        permission_manager: PermissionManager,
        kill_switch: KillSwitchController,
        ops_store: OperationsStore | NoOpOperationsStore,
        audit: AuditService,
        event_bus: EventBus | None = None,
    ) -> None:
        self._registry = registry
        self._permissions = permission_manager
        self._kill_switch = kill_switch
        self._ops = ops_store
        self._audit = audit
        self._event_bus = event_bus

    @property
    def registry(self) -> ToolRegistry:
        return self._registry

    @property
    def kill_switch(self) -> KillSwitchController:
        return self._kill_switch

    def _persist_and_emit(
        self,
        result: ToolResult,
        *,
        agent_id: str,
        task_id: str | None,
        step_id: str | None,
        args_redacted: Mapping[str, Any],
    ) -> ToolResult:
        inv_id = str(uuid.uuid4())
        result.invocation_id = inv_id
        try:
            self._ops.record_tool_invocation(
                {
                    "id": inv_id,
                    "task_id": task_id,
                    "step_id": step_id,
                    "agent_id": agent_id,
                    "tool_name": result.tool_name,
                    "risk_level": result.risk_level,
                    "args_redacted": dict(args_redacted),
                    "status": result.status,
                    "output_summary": result.summary,
                    "duration_ms": result.duration_ms,
                    "approval_id": result.approval_id,
                    "error": result.error,
                    "tainted": result.tainted,
                    "result": result.data if isinstance(result.data, (dict, list, str, int, float, bool)) else None,
                    "canonical_path": result.canonical_path,
                    "cancelled": result.cancelled,
                }
            )
        except Exception:
            pass

        if self._event_bus is not None:
            try:
                self._event_bus.publish(
                    "tools.invoked",
                    {
                        "invocation_id": inv_id,
                        "tool_name": result.tool_name,
                        "status": result.status,
                        "risk_level": result.risk_level,
                        "duration_ms": result.duration_ms,
                        "agent_id": agent_id,
                        "task_id": task_id,
                        "tainted": result.tainted,
                    },
                )
            except Exception:
                pass
        return result

    async def invoke(
        self,
        tool_name: str,
        args: Mapping[str, Any] | None = None,
        *,
        actor: str = "user_ui",
        agent_id: str = "jarvis",
        task_id: str | None = None,
        step_id: str | None = None,
        approval_id: str | None = None,
        tainted: bool = False,
        taint_sources: tuple[str, ...] = (),
        claimed_risk: str | None = None,
        timeout_s: float | None = None,
        reason: str = "",
    ) -> ToolResult:
        started = time.perf_counter()
        clean_name = tool_name.strip().lower()
        safe_args = dict(args or {})
        args_redacted = _redact_args(safe_args)
        spec_risk = resolve_operation_spec(clean_name).risk_level
        record_trace_event(
            event_type="tool_selected",
            component="tool_engine",
            task_id=task_id,
            summary=f"Tool selezionato: {clean_name} (rischio {spec_risk})",
            data={"tool_name": clean_name, "risk_level": spec_risk, "actor": actor, "agent_id": agent_id},
        )
        record_trace_event(
            event_type="tool_args",
            component="tool_engine",
            task_id=task_id,
            summary=f"Argomenti redatti per {clean_name}",
            data={"tool_name": clean_name, "args": args_redacted},
        )

        # 1) Kill Switch globale: arresta ogni esecuzione finché l'utente non resetta.
        if self._kill_switch.is_active:
            res = ToolResult(
                ok=False,
                tool_name=clean_name,
                status="kill_switch_active",
                summary="Esecuzione bloccata: Kill Switch globale attivo.",
                error="Disattiva manualmente il Kill Switch dalla UI per riprendere le operazioni.",
                error_code="kill_switch_active",
                duration_ms=int((time.perf_counter() - started) * 1000),
                risk_level=spec_risk,
                cancelled=True,
            )
            self._audit.record(
                event_type="tool.blocked",
                outcome="kill_switch_active",
                actor=actor,
                severity="warning",
                task_id=task_id,
                target_summary=clean_name,
            )
            return self._persist_and_emit(res, agent_id=agent_id, task_id=task_id, step_id=step_id, args_redacted=args_redacted)

        # 2) Lookup nel registro.
        adapter = self._registry.get(clean_name)
        if adapter is None:
            res = ToolResult(
                ok=False,
                tool_name=clean_name,
                status="denied",
                summary=f"Tool sconosciuto o non registrato: {clean_name}",
                error="Tool non disponibile nel registro backend.",
                error_code="tool_not_found",
                duration_ms=int((time.perf_counter() - started) * 1000),
                risk_level="high",
            )
            return self._persist_and_emit(res, agent_id=agent_id, task_id=task_id, step_id=step_id, args_redacted=args_redacted)

        # 3) Disponibilità reale sulla piattaforma corrente.
        avail = adapter.availability()
        if not avail.available:
            res = ToolResult(
                ok=False,
                tool_name=clean_name,
                status="unavailable",
                summary=f"Tool non disponibile: {avail.reason or 'requisito mancante'}",
                error=avail.reason or "Tool non disponibile su questa piattaforma.",
                error_code="tool_unavailable",
                duration_ms=int((time.perf_counter() - started) * 1000),
                risk_level=adapter.spec.backend_risk_level,
            )
            return self._persist_and_emit(res, agent_id=agent_id, task_id=task_id, step_id=step_id, args_redacted=args_redacted)

        # 4) Validazione argomenti.
        try:
            adapter.validate_args(safe_args)
        except ToolExecutionError as exc:
            res = ToolResult(
                ok=False,
                tool_name=clean_name,
                status="failed",
                summary=exc.message,
                error=exc.message,
                error_code=exc.code,
                duration_ms=int((time.perf_counter() - started) * 1000),
                risk_level=adapter.spec.backend_risk_level,
            )
            return self._persist_and_emit(res, agent_id=agent_id, task_id=task_id, step_id=step_id, args_redacted=args_redacted)
        except ValueError as exc:
            res = ToolResult(
                ok=False,
                tool_name=clean_name,
                status="failed",
                summary=str(exc),
                error=str(exc),
                error_code="invalid_args",
                duration_ms=int((time.perf_counter() - started) * 1000),
                risk_level=adapter.spec.backend_risk_level,
            )
            return self._persist_and_emit(res, agent_id=agent_id, task_id=task_id, step_id=step_id, args_redacted=args_redacted)

        # 5) Verifica autorizzazione deterministica tramite PermissionManager + PathGuard (fail-closed).
        try:
            evaluation = self._permissions.evaluate(
                PermissionRequest(
                    operation=clean_name,
                    target_summary=adapter.target_summary(safe_args),
                    target_path=adapter.target_path(safe_args),
                    actor=actor,
                    agent_id=agent_id,
                    task_id=task_id,
                    args_redacted=args_redacted,
                    tainted=tainted,
                    taint_sources=taint_sources,
                    claimed_risk=claimed_risk,
                    approval_id=approval_id,
                    reason=reason,
                )
            )
        except Exception as exc:
            err_msg = f"Errore valutazione permessi (fail-closed): {type(exc).__name__}"
            res = ToolResult(
                ok=False,
                tool_name=clean_name,
                status="denied",
                summary=err_msg,
                error=redact_secrets(str(exc))[:300] or err_msg,
                error_code="permission_evaluation_error",
                duration_ms=int((time.perf_counter() - started) * 1000),
                risk_level="high",
                tainted=tainted,
                taint_sources=taint_sources,
            )
            self._audit.record(
                event_type="permission.evaluation_failed",
                outcome="denied",
                actor=actor,
                severity="critical",
                task_id=task_id,
                target_summary=clean_name,
                metadata={"error_type": type(exc).__name__, "agent_id": agent_id},
            )
            return self._persist_and_emit(res, agent_id=agent_id, task_id=task_id, step_id=step_id, args_redacted=args_redacted)

        record_trace_event(
            event_type="permission_decision",
            component="permission_manager",
            task_id=task_id,
            status="ok" if evaluation.allowed else ("awaiting_permission" if evaluation.requires_ui_confirmation else "denied"),
            summary=f"Permesso {clean_name}: {'ALLOW' if evaluation.allowed else ('ASK_GUI' if evaluation.requires_ui_confirmation else 'DENY')}",
            data={
                "tool_name": clean_name,
                "allowed": evaluation.allowed,
                "requires_ui_confirmation": evaluation.requires_ui_confirmation,
                "effective_risk": evaluation.effective_risk,
                "violation_code": evaluation.violation_code,
            },
        )
        if not evaluation.allowed:
            status = "awaiting_approval" if evaluation.requires_ui_confirmation else "denied"
            res = ToolResult(
                ok=False,
                tool_name=clean_name,
                status=status,
                summary=evaluation.reason,
                error=None if evaluation.requires_ui_confirmation else evaluation.reason,
                error_code=evaluation.violation_code or ("approval_required" if evaluation.requires_ui_confirmation else "permission_denied"),
                duration_ms=int((time.perf_counter() - started) * 1000),
                risk_level=evaluation.effective_risk,
                approval_id=evaluation.approval_id,
                requires_ui_confirmation=evaluation.requires_ui_confirmation,
                canonical_path=evaluation.canonical_path,
                tainted=tainted,
                taint_sources=taint_sources,
            )
            return self._persist_and_emit(res, agent_id=agent_id, task_id=task_id, step_id=step_id, args_redacted=args_redacted)

        record_trace_event(
            event_type="execution_start",
            component="tool_engine",
            task_id=task_id,
            summary=f"Esecuzione avviata: {clean_name}",
            data={"tool_name": clean_name, "timeout_s": float(timeout_s or adapter.spec.default_timeout_s)},
        )

        # 6) Esecuzione isolata con timeout e race immediata contro il cancel event del Kill Switch.
        effective_timeout = max(1.0, min(300.0, float(timeout_s or adapter.spec.default_timeout_s)))
        cancel_ev = self._kill_switch.create_cancel_event()
        if cancel_ev.is_set() or self._kill_switch.is_active:
            self._kill_switch.release_cancel_event(cancel_ev)
            res = ToolResult(
                ok=False,
                tool_name=clean_name,
                status="kill_switch_active",
                summary="Esecuzione bloccata prima dell'avvio: Kill Switch globale attivo.",
                error="Disattiva manualmente il Kill Switch dalla UI per riprendere le operazioni.",
                error_code="kill_switch_active",
                duration_ms=int((time.perf_counter() - started) * 1000),
                risk_level=evaluation.effective_risk,
                canonical_path=evaluation.canonical_path,
                cancelled=True,
            )
            return self._persist_and_emit(res, agent_id=agent_id, task_id=task_id, step_id=step_id, args_redacted=args_redacted)

        ctx = ToolContext(
            actor=actor,
            agent_id=agent_id,
            task_id=task_id,
            step_id=step_id,
            approval_id=approval_id,
            tainted=tainted,
            taint_sources=taint_sources,
            canonical_path=evaluation.canonical_path,
            cancel_event=cancel_ev,
            timeout_s=effective_timeout,
        )

        async def _cleanup_inputs() -> None:
            release_fn = getattr(adapter, "release_all_inputs", None)
            if callable(release_fn):
                try:
                    maybe = release_fn()
                    if asyncio.iscoroutine(maybe):
                        await maybe
                except Exception:
                    pass

        exec_task: asyncio.Task[ToolResult] | None = None
        cancel_task: asyncio.Task[bool] | None = None
        try:
            exec_task = asyncio.create_task(adapter.execute(safe_args, ctx))
            cancel_task = asyncio.create_task(cancel_ev.wait())
            done, pending = await asyncio.wait(
                {exec_task, cancel_task},
                timeout=effective_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

            if not done:
                await _cleanup_inputs()
                result = ToolResult(
                    ok=False,
                    tool_name=clean_name,
                    status="timeout",
                    summary=f"Timeout dopo {effective_timeout:.1f}s.",
                    error=f"Il tool '{clean_name}' ha superato il limite di {effective_timeout:.1f}s.",
                    error_code="tool_timeout",
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    risk_level=evaluation.effective_risk,
                    canonical_path=evaluation.canonical_path,
                    cancelled=True,
                )
            elif cancel_task in done and (exec_task not in done or cancel_ev.is_set()):
                await _cleanup_inputs()
                result = ToolResult(
                    ok=False,
                    tool_name=clean_name,
                    status="kill_switch_active",
                    summary="Esecuzione interrotta dal Kill Switch globale.",
                    error="Kill Switch attivato durante l'esecuzione del tool.",
                    error_code="kill_switch_active",
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    risk_level=evaluation.effective_risk,
                    canonical_path=evaluation.canonical_path,
                    cancelled=True,
                )
            else:
                result = exec_task.result()
                result.duration_ms = int((time.perf_counter() - started) * 1000)
                result.risk_level = evaluation.effective_risk
                result.canonical_path = result.canonical_path or evaluation.canonical_path
                if adapter.spec.produces_taint:
                    merged_sources = tuple(dict.fromkeys([*result.taint_sources, *adapter.spec.produces_taint, *taint_sources]))
                    result.tainted = True
                    result.taint_sources = merged_sources
                elif tainted:
                    result.tainted = True
                    result.taint_sources = tuple(dict.fromkeys([*result.taint_sources, *taint_sources]))
        except asyncio.TimeoutError:
            await _cleanup_inputs()
            result = ToolResult(
                ok=False,
                tool_name=clean_name,
                status="timeout",
                summary=f"Timeout dopo {effective_timeout:.1f}s.",
                error=f"Il tool '{clean_name}' ha superato il limite di {effective_timeout:.1f}s.",
                error_code="tool_timeout",
                duration_ms=int((time.perf_counter() - started) * 1000),
                risk_level=evaluation.effective_risk,
                canonical_path=evaluation.canonical_path,
                cancelled=True,
            )
        except asyncio.CancelledError:
            await _cleanup_inputs()
            if exec_task is not None and not exec_task.done():
                exec_task.cancel()
            if cancel_task is not None and not cancel_task.done():
                cancel_task.cancel()
            result = ToolResult(
                ok=False,
                tool_name=clean_name,
                status="cancelled",
                summary="Invocazione annullata.",
                error="Operazione interrotta.",
                error_code="cancelled",
                duration_ms=int((time.perf_counter() - started) * 1000),
                risk_level=evaluation.effective_risk,
                canonical_path=evaluation.canonical_path,
                cancelled=True,
            )
        except ToolExecutionError as exc:
            result = ToolResult(
                ok=False,
                tool_name=clean_name,
                status="failed",
                summary=exc.message,
                error=exc.message,
                error_code=exc.code,
                duration_ms=int((time.perf_counter() - started) * 1000),
                risk_level=evaluation.effective_risk,
                canonical_path=evaluation.canonical_path,
            )
        except Exception as exc:
            await _cleanup_inputs()
            result = ToolResult(
                ok=False,
                tool_name=clean_name,
                status="failed",
                summary=f"Errore interno tool: {type(exc).__name__}",
                error=redact_secrets(str(exc))[:400],
                error_code="tool_internal_error",
                duration_ms=int((time.perf_counter() - started) * 1000),
                risk_level=evaluation.effective_risk,
                canonical_path=evaluation.canonical_path,
            )
        finally:
            self._kill_switch.release_cancel_event(cancel_ev)

        self._audit.record(
            event_type="tool.executed",
            outcome=result.status,
            actor=actor,
            severity="info" if result.ok else "warning",
            task_id=task_id,
            target_summary=f"{clean_name} -> {result.canonical_path or adapter.target_summary(safe_args)}",
            metadata={
                "agent_id": agent_id,
                "risk_level": result.risk_level,
                "duration_ms": result.duration_ms,
                "tainted": result.tainted,
                "error_code": result.error_code,
            },
        )
        return self._persist_and_emit(result, agent_id=agent_id, task_id=task_id, step_id=step_id, args_redacted=args_redacted)
