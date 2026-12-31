"""Task Orchestrator persistente su operations.db con DAG, esecuzione parallela, handoff e Model Router (JARVIS v0.4.3)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from app.agents.intelligent_orchestrator import (
    MUTATING_SERIAL_TOOLS,
    select_specialist_strategy,
    verify_upstream_evidence,
)
from app.agents.specialists import build_specialist_registry
from app.events.bus import EventBus
from app.ops_store.repository import NoOpOperationsStore, OperationsStore
from app.routing.leases import GpuLeaseCoordinator
from app.security.audit import AuditService
from app.security.permissions import resolve_operation_spec
from app.tools.engine import ToolExecutionEngine
from app.tools.lifecycle import KillSwitchController

_RISK_RANK = {"low": 0, "medium": 1, "high": 2}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def classify_failure(
    *,
    status: str = "",
    error: str = "",
    error_code: str = "",
) -> str:
    """Classifica strutturalmente un fallimento operativo per guidare recovery o stop sicuro."""
    st = (status or "").strip().lower()
    code = (error_code or "").strip().lower()
    msg = (error or "").strip().lower()

    if st == "kill_switch_active" or code == "kill_switch_active" or "kill switch" in msg:
        return "kill_switch"
    if st == "stale_context" or code in {"stale_context", "repeated_stale_click"} or "obsolet" in msg:
        return "stale_context"
    if st == "denied" or code in {"permission_denied", "path_denied", "unsafe_url_scheme", "unsafe_url_host"} or "non autorizzat" in msg:
        return "permission_denied"
    if st in {"unavailable", "windows_only", "internet_disabled"} or code in {"windows_only", "powershell_missing", "unavailable"}:
        return "unavailable"
    if code in {"window_not_found", "app_not_found", "monitor_not_found", "target_not_found"} or "non trovato" in msg or "non trovata" in msg:
        return "target_not_found"
    if "timeout" in code or "timeout" in msg:
        return "timeout"
    if code == "verification_failed" or "verifica fallita" in msg:
        return "verification_failed"
    return "execution_error"


class TaskOrchestrator:
    """Coordina i 7 specialisti locali con persistenza, collaborazione strutturata e sicurezza backend."""

    def __init__(
        self,
        *,
        ops_store: OperationsStore | NoOpOperationsStore,
        tool_engine: ToolExecutionEngine,
        kill_switch: KillSwitchController,
        audit: AuditService,
        event_bus: EventBus | None = None,
        lease_coordinator: GpuLeaseCoordinator | None = None,
        model_router: Any | None = None,
        experience_store: Any | None = None,
        max_concurrent_steps: int = 3,
        max_correction_cycles: int = 2,
    ) -> None:
        self._ops = ops_store
        self._tools = tool_engine
        self._kill_switch = kill_switch
        self._audit = audit
        self._event_bus = event_bus
        self._leases = lease_coordinator
        self._router = model_router
        self._experiences = experience_store
        self._agents = build_specialist_registry()
        self._max_concurrent = max(1, min(6, int(max_concurrent_steps)))
        self._max_correction_cycles = max(0, min(4, int(max_correction_cycles)))
        self._running_handles: dict[str, asyncio.Task[Any]] = {}
        self._pause_flags: set[str] = set()
        self._cancel_flags: set[str] = set()

        self._kill_switch.register_hook("task_orchestrator", self._on_kill_switch)

    def attach_model_router(self, model_router: Any) -> None:
        self._router = model_router

    def attach_experience_store(self, experience_store: Any | None) -> None:
        self._experiences = experience_store

    def _record_task_experience(self, task: dict[str, Any] | None, steps: list[dict[str, Any]]) -> None:
        store = self._experiences
        if store is None or task is None or not hasattr(store, "record_experience"):
            return
        status = str(task.get("status") or "").lower()
        if status in {"cancelled", "waiting_approval", "running", "paused"}:
            return
        tools = [str(s.get("tool_name") or "") for s in steps if s.get("tool_name")]
        try:
            store.record_experience(
                kind="success" if status == "completed" else "error",
                situation=str(task.get("title") or task.get("goal") or "Task multi-step"),
                goal=str(task.get("goal") or task.get("title") or "Task orchestrato"),
                actions=tools[:12],
                tools_used=tools[:12],
                outcome_status="succeeded" if status == "completed" else status,
                observed_result=str(task.get("result_summary") or ""),
                error_summary=str(task.get("error") or ""),
                component="orchestrator",
                scope_type="situational",
                epistemic_status="verified_experience",
                success_delta=1 if status == "completed" else 0,
                failure_delta=1 if status == "failed" else 0,
            )
        except Exception:
            pass

    def get_experience_guidance(
        self,
        goal_text: str,
        tool_names: list[str] | tuple[str, ...] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Legge attivamente l'ExperienceStore durante la pianificazione e la scelta strategie."""
        store = self._experiences
        if store is None:
            return "", []
        hints = ""
        avoided: list[dict[str, Any]] = []
        try:
            if hasattr(store, "retrieve_relevant") and hasattr(store, "format_for_prompt"):
                items = store.retrieve_relevant(goal_text, limit=5)
                hints = store.format_for_prompt(items, max_chars=900)
        except Exception:
            hints = ""
        try:
            if hasattr(store, "get_strategy_advice") and tool_names:
                for raw_name in tool_names:
                    tname = str(raw_name or "").strip().lower()
                    if not tname:
                        continue
                    advice = store.get_strategy_advice(tname, context_text=goal_text)
                    if advice.get("should_avoid"):
                        avoided.append(advice)
        except Exception:
            avoided = []
        return hints, avoided[:5]

    def begin_live_task(
        self,
        *,
        title: str,
        goal: str,
        origin: str = "chat",
        conversation_id: str | None = None,
        priority: str = "medium",
    ) -> str | None:
        """Crea e avvia subito un task tracciato nel TaskOrchestrator prima di eseguire i tool."""
        if self._kill_switch.is_active:
            return None
        try:
            task_id = str(uuid.uuid4())
            clean_title = title.strip()[:180] or goal.strip()[:80]
            self._ops.create_task(
                {
                    "id": task_id,
                    "title": clean_title,
                    "goal": goal.strip()[:4000],
                    "status": "running",
                    "priority": priority if priority in {"low", "medium", "high"} else "medium",
                    "origin": origin,
                    "conversation_id": conversation_id,
                    "budget": {
                        "max_steps": 24,
                        "max_retries_per_step": 1,
                        "max_concurrent_steps": self._max_concurrent,
                        "max_correction_cycles": self._max_correction_cycles,
                    },
                }
            )
            self._audit.record(
                event_type="agent.task_created",
                outcome="running",
                actor=origin,
                task_id=task_id,
                target_summary=clean_title,
                metadata={"live": True, "conversation_id": conversation_id},
            )
            self._emit("agents.task_updated", {"task_id": task_id, "status": "running", "title": clean_title})
            return task_id
        except Exception:
            return None

    def record_live_step(
        self,
        task_id: str,
        *,
        seq: int,
        tool_name: str,
        args: dict[str, Any] | None = None,
        status: str = "completed",
        stage: str = "result_observed",
        evidence: str = "",
        error: str = "",
        agent_id: str = "system",
        tainted: bool = False,
    ) -> str | None:
        """Registra in tempo reale uno step reale nel ciclo di vita del TaskOrchestrator."""
        try:
            step_status = {
                "succeeded": "completed",
                "completed": "completed",
                "partially_completed": "partially_completed",
                "awaiting_approval": "waiting_approval",
                "waiting_approval": "waiting_approval",
                "cancelled": "cancelled",
                "kill_switch_active": "cancelled",
                "unavailable": "needs_review",
                "stale_context": "stale_context",
                "needs_review": "needs_review",
                "failed": "failed",
            }.get(str(status).lower(), "needs_review")
            step_id = str(uuid.uuid4())
            now_iso = _utc_now_iso()
            self._ops.insert_task_step(
                {
                    "id": step_id,
                    "task_id": task_id,
                    "seq": max(1, int(seq)),
                    "agent_id": agent_id if agent_id in self._agents else "system",
                    "description": f"{tool_name}: {step_status}",
                    "status": step_status,
                    "depends_on": [],
                    "max_retries": 0,
                    "idempotent": True,
                    "tool_name": tool_name,
                    "args": dict(args or {}),
                    "reasoning_note": evidence[:300] or None,
                }
            )
            self._ops.update_task_step(
                step_id,
                status=step_status,
                stage=stage[:80] if stage else None,
                error=error[:500] if error else None,
                output_summary=evidence[:500] if evidence else None,
                verification_status="verified" if step_status == "completed" else ("failed" if step_status == "failed" else "unverified"),
                tainted=tainted,
                finished_at=now_iso if step_status in {"completed", "failed", "cancelled", "partially_completed", "needs_review", "stale_context"} else None,
            )
            self._emit("agents.step_updated", {"task_id": task_id, "step_id": step_id, "status": step_status, "tool_name": tool_name})
            return step_id
        except Exception:
            return None

    def finalize_live_task(
        self,
        task_id: str,
        *,
        status: str,
        result_summary: str = "",
        error: str = "",
    ) -> dict[str, Any] | None:
        """Chiude formalmente un task live, emette eventi e registra l'esperienza verificata."""
        try:
            ops_status = {
                "succeeded": "completed",
                "completed": "completed",
                "awaiting_permission": "waiting_approval",
                "awaiting_approval": "waiting_approval",
                "waiting_approval": "waiting_approval",
                "partially_completed": "partially_completed",
                "partial": "partially_completed",
                "needs_review": "needs_review",
                "unavailable": "needs_review",
                "failed": "failed",
                "impossible": "failed",
                "cancelled": "cancelled",
            }.get(str(status).lower(), "needs_review")
            terminal = ops_status in {"completed", "failed", "cancelled", "partially_completed", "needs_review"}
            updated = self._ops.update_task(
                task_id,
                status=ops_status,
                result_summary=result_summary[:600] if result_summary else None,
                error=error[:500] if error else None,
                finished_at=_utc_now_iso() if terminal else None,
            )
            steps = self._ops.list_task_steps(task_id)
            if terminal:
                self._record_task_experience(updated, steps)
            self._emit("agents.task_updated", {"task_id": task_id, "status": ops_status, "summary": result_summary[:200]})
            return updated
        except Exception:
            return None

    def _mark_active_steps_cancelled(self, task_id: str, reason: str) -> None:
        try:
            now_iso = _utc_now_iso()
            for st in self._ops.list_task_steps(task_id):
                if st.get("status") in {"running", "pending", "waiting_approval"}:
                    self._ops.update_task_step(
                        st["id"],
                        status="cancelled",
                        stage="kill_switch_active",
                        error=reason,
                        finished_at=now_iso,
                    )
        except Exception:
            pass

    def _merge_checkpoint(self, task_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        """Aggiorna il checkpoint senza cancellare campi persistenti come live_instructions."""
        current = self._ops.get_task(task_id)
        existing = (
            dict(current.get("checkpoint") or {})
            if current is not None and isinstance(current.get("checkpoint"), dict)
            else {}
        )
        existing.update(updates)
        return existing

    def _on_kill_switch(self, reason: str) -> None:
        kill_reason = f"Arrestato dal Kill Switch globale: {reason}" if reason else "Arrestato dal Kill Switch globale"
        for task_id in list(self._running_handles.keys()):
            self._cancel_flags.add(task_id)
            h = self._running_handles.get(task_id)
            if h is not None and not h.done():
                h.cancel()
            self._mark_active_steps_cancelled(task_id, kill_reason)
            self._ops.update_task(
                task_id,
                status="cancelled",
                error=kill_reason,
                finished_at=_utc_now_iso(),
            )
            self._emit("agents.task_updated", {"task_id": task_id, "status": "cancelled", "reason": kill_reason})

    def _emit(self, event_type: str, payload: Mapping[str, Any]) -> None:
        if self._event_bus is not None:
            try:
                self._event_bus.publish(event_type, dict(payload))
            except Exception:
                pass

    def _record_agent_message(
        self,
        *,
        task_id: str,
        step_id: str | None,
        from_agent: str,
        to_agent: str,
        message_type: str,
        summary: str,
        payload: dict[str, Any] | None = None,
        tainted: bool = False,
    ) -> None:
        try:
            self._ops.insert_agent_message(
                {
                    "task_id": task_id,
                    "step_id": step_id,
                    "from_agent": from_agent,
                    "to_agent": to_agent,
                    "message_type": message_type,
                    "summary": summary,
                    "payload": payload or {},
                    "tainted": tainted,
                }
            )
            self._emit(
                "agents.message",
                {
                    "task_id": task_id,
                    "from_agent": from_agent,
                    "to_agent": to_agent,
                    "message_type": message_type,
                    "summary": summary[:200],
                    "tainted": tainted,
                },
            )
        except Exception:
            pass

    async def _resolve_model_for_agent(self, agent_id: str, description: str) -> str | None:
        """Interroga dinamicamente l'Intelligent Model Router senza caricare 7 modelli insieme."""
        if self._router is None:
            return None
        spec = self._agents.get(agent_id)
        hint = spec.routing_hint if spec else "general"
        route_fn = getattr(self._router, "route_request", None)
        if callable(route_fn):
            try:
                decision = await route_fn(
                    message=description[:400],
                    input_mode="text",
                    record_log=False,
                )
                return str(getattr(decision, "selected_model", None) or getattr(decision, "model", None) or "") or None
            except Exception:
                return getattr(self._router, "_default_model", None)
        selector = getattr(self._router, "select_model", None)
        if not callable(selector):
            return getattr(self._router, "_default_model", None)
        try:
            decision = selector(
                prompt=description[:400],
                input_mode="agent",
                task_hint=hint,
            )
            if isinstance(decision, dict):
                return str(decision.get("model") or decision.get("selected_model") or "") or None
            return str(getattr(decision, "model", None) or getattr(decision, "selected_model", None) or "") or None
        except Exception:
            return None

    def list_agents(self) -> list[dict[str, Any]]:
        running_tasks = self._ops.list_tasks(status="running", limit=100)
        counts: dict[str, int] = {}
        current_task_by_agent: dict[str, str] = {}
        for t in running_tasks:
            for st in self._ops.list_task_steps(t["id"]):
                if st.get("status") == "running":
                    aid = str(st.get("agent_id") or "")
                    counts[aid] = counts.get(aid, 0) + 1
                    current_task_by_agent.setdefault(aid, str(t.get("title") or t["id"]))

        history = self._ops.list_agent_step_history(limit=200)
        by_agent: dict[str, list[dict[str, Any]]] = {}
        for item in history:
            aid = str(item.get("agent_id") or "")
            by_agent.setdefault(aid, []).append(item)

        out: list[dict[str, Any]] = []
        for aid, spec in self._agents.items():
            cnt = counts.get(aid, 0)
            items = by_agent.get(aid, [])
            latest = items[0] if items else None
            completed_cnt = sum(1 for i in items if i.get("status") == "completed")
            failed_cnt = sum(1 for i in items if i.get("status") == "failed")
            runtime_meta = {
                "current_task": current_task_by_agent.get(aid),
                "current_model": (latest or {}).get("model_used"),
                "last_activity_at": (latest or {}).get("finished_at") or (latest or {}).get("started_at"),
                "last_result": (latest or {}).get("output_summary") or (latest or {}).get("error"),
                "completed_count": completed_cnt,
                "failed_count": failed_cnt,
                "recent_history": [
                    {
                        "task_id": i.get("task_id"),
                        "task_title": i.get("task_title"),
                        "description": i.get("description"),
                        "status": i.get("status"),
                        "tool_name": i.get("tool_name"),
                        "model_used": i.get("model_used"),
                        "verification_status": i.get("verification_status"),
                        "finished_at": i.get("finished_at"),
                    }
                    for i in items[:6]
                ],
            }
            out.append(
                spec.to_dict(
                    active_tasks=cnt,
                    status="busy" if cnt > 0 else "idle",
                    runtime_meta=runtime_meta,
                )
            )
        return out

    def list_agent_history(self, *, agent_id: str | None = None, limit: int = 80) -> list[dict[str, Any]]:
        return self._ops.list_agent_step_history(agent_id=agent_id, limit=limit)

    def list_agent_messages(self, *, task_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        return self._ops.list_agent_messages(task_id=task_id, limit=limit)

    def preview_strategy(self, goal: str, *, origin: str = "user") -> dict[str, Any]:
        return select_specialist_strategy(goal, origin=origin).to_dict()

    def _build_default_plan(self, goal: str, *, origin: str = "user") -> list[dict[str, Any]]:
        return select_specialist_strategy(goal, origin=origin).steps

    def plan_and_create_task(
        self,
        *,
        goal: str,
        title: str | None = None,
        priority: str = "medium",
        origin: str = "user",
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        decision = select_specialist_strategy(goal, origin=origin)
        clean_title = (title or goal).strip()[:120]
        created = self.create_task(
            title=clean_title,
            goal=goal,
            priority=priority,
            origin=origin,
            conversation_id=conversation_id,
            steps=decision.steps,
        )
        task_id = created["task"]["id"]
        self._record_agent_message(
            task_id=task_id,
            step_id=None,
            from_agent="orchestrator",
            to_agent=decision.selected_agents[0] if decision.selected_agents else "personal_assistant",
            message_type="task_assignment",
            summary=decision.reason,
            payload=decision.to_dict(),
        )
        return {**created, "strategy": decision.to_dict()}

    def create_task(
        self,
        *,
        title: str,
        goal: str,
        priority: str = "medium",
        origin: str = "user",
        conversation_id: str | None = None,
        steps: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        task_id = str(uuid.uuid4())
        clean_title = title.strip()[:180] or goal.strip()[:80]
        clean_prio = priority.strip().lower()
        if clean_prio not in {"low", "medium", "high"}:
            clean_prio = "medium"
        task = self._ops.create_task(
            {
                "id": task_id,
                "title": clean_title,
                "goal": goal.strip()[:4000],
                "status": "pending",
                "priority": clean_prio,
                "origin": origin,
                "conversation_id": conversation_id,
                "budget": {
                    "max_steps": 24,
                    "max_retries_per_step": 1,
                    "max_concurrent_steps": self._max_concurrent,
                    "max_correction_cycles": self._max_correction_cycles,
                },
            }
        )
        plan_steps = steps if steps else self._build_default_plan(goal, origin=origin)
        created_steps: list[dict[str, Any]] = []
        id_map: dict[str, str] = {}
        for idx, raw_step in enumerate(plan_steps[:24], start=1):
            agent_id = str(raw_step.get("agent_id") or "personal_assistant").strip()
            if agent_id not in self._agents:
                agent_id = "personal_assistant"
            step_id = str(raw_step.get("id") or uuid.uuid4())
            if raw_step.get("id"):
                id_map[str(raw_step["id"])] = step_id
            deps = [id_map.get(str(d), str(d)) for d in (raw_step.get("depends_on") or [])]
            created_steps.append(
                self._ops.insert_task_step(
                    {
                        "id": step_id,
                        "task_id": task_id,
                        "seq": int(raw_step.get("seq") or idx),
                        "agent_id": agent_id,
                        "description": str(raw_step.get("description") or f"Step {idx}"),
                        "status": "pending",
                        "depends_on": deps,
                        "max_retries": max(0, min(3, int(raw_step.get("max_retries", 1)))),
                        "idempotent": bool(raw_step.get("idempotent", True)),
                        "tool_name": raw_step.get("tool_name"),
                        "args": dict(raw_step.get("args") or {}),
                        "reasoning_note": raw_step.get("reasoning_note"),
                    }
                )
            )

        self._audit.record(
            event_type="agent.task_created",
            outcome="created",
            actor=origin,
            task_id=task_id,
            target_summary=clean_title,
            metadata={"step_count": len(created_steps), "priority": clean_prio},
        )
        self._emit("agents.task_updated", {"task_id": task_id, "status": "pending", "title": clean_title})
        return {"task": task, "steps": created_steps}

    def list_tasks(self, *, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        tasks = self._ops.list_tasks(status=status, limit=limit)
        out: list[dict[str, Any]] = []
        for t in tasks:
            steps = self._ops.list_task_steps(t["id"])
            out.append({**t, "steps": steps})
        return out

    def get_task_detail(self, task_id: str) -> dict[str, Any] | None:
        task = self._ops.get_task(task_id)
        if task is None:
            return None
        steps = self._ops.list_task_steps(task_id)
        invocations = self._ops.list_tool_invocations(task_id=task_id, limit=100)
        messages = self._ops.list_agent_messages(task_id=task_id, limit=100)
        return {"task": task, "steps": steps, "invocations": invocations, "messages": messages}

    def pause_task(self, task_id: str) -> dict[str, Any] | None:
        task = self._ops.get_task(task_id)
        if task is None:
            return None
        self._pause_flags.add(task_id)
        updated = self._ops.update_task(task_id, status="paused")
        self._emit("agents.task_updated", {"task_id": task_id, "status": "paused"})
        return updated

    def instruct_task(
        self,
        task_id: str,
        instruction: str,
        *,
        new_goal: str | None = None,
        actor: str = "user_ui",
    ) -> dict[str, Any] | None:
        """Inietta una nuova istruzione o aggiorna l'obiettivo di un task attivo/in pausa."""
        task = self._ops.get_task(task_id)
        if task is None:
            return None
        clean_instruction = instruction.strip()[:2000]
        if not clean_instruction:
            raise ValueError("Istruzione vuota.")
        checkpoint = dict(task.get("checkpoint") or {}) if isinstance(task.get("checkpoint"), dict) else {}
        instructions = list(checkpoint.get("live_instructions") or [])
        instructions.append({"text": clean_instruction, "at": _utc_now_iso(), "actor": actor})
        checkpoint["live_instructions"] = instructions[-12:]
        checkpoint["latest_instruction"] = clean_instruction

        update_kwargs: dict[str, Any] = {"checkpoint": checkpoint}
        if new_goal and new_goal.strip():
            update_kwargs["goal"] = new_goal.strip()[:4000]
        updated = self._ops.update_task(task_id, **update_kwargs)
        self._record_agent_message(
            task_id=task_id,
            step_id=None,
            from_agent=actor,
            to_agent="orchestrator",
            message_type="user_instruction",
            summary=clean_instruction[:240],
            payload={"new_goal": new_goal.strip()[:500] if new_goal and new_goal.strip() else None},
        )
        self._audit.record(
            event_type="agent.task_instructed",
            outcome="updated",
            actor=actor,
            task_id=task_id,
            target_summary=task["title"],
            metadata={"goal_updated": bool(new_goal and new_goal.strip())},
        )
        self._emit(
            "agents.task_updated",
            {
                "task_id": task_id,
                "status": updated["status"] if updated else task["status"],
                "latest_instruction": clean_instruction[:200],
            },
        )
        return updated

    def cancel_task(self, task_id: str) -> dict[str, Any] | None:
        task = self._ops.get_task(task_id)
        if task is None:
            return None
        self._cancel_flags.add(task_id)
        h = self._running_handles.get(task_id)
        if h is not None and not h.done():
            h.cancel()
        for st in self._ops.list_task_steps(task_id):
            if st["status"] in {"pending", "running", "waiting_approval", "paused"}:
                self._ops.update_task_step(
                    st["id"],
                    status="cancelled",
                    stage="cancelled",
                    finished_at=_utc_now_iso(),
                )
        updated = self._ops.update_task(task_id, status="cancelled", finished_at=_utc_now_iso())
        self._audit.record(
            event_type="agent.task_cancelled",
            outcome="cancelled",
            actor="user_ui",
            task_id=task_id,
            target_summary=task["title"],
        )
        self._emit("agents.task_updated", {"task_id": task_id, "status": "cancelled"})
        return updated

    async def _run_single_step(
        self,
        *,
        task: dict[str, Any],
        step: dict[str, Any],
        all_steps_by_id: dict[str, dict[str, Any]],
        task_tainted: bool,
        approval_id: str | None,
        semaphore: asyncio.Semaphore,
    ) -> dict[str, Any]:
        task_id = task["id"]
        agent = self._agents.get(step["agent_id"]) or self._agents["personal_assistant"]
        tool_name = str(step.get("tool_name") or "").strip().lower()

        # Sicurezza non negoziabile: verifica allowlist e ceiling dell'agente lato backend.
        if tool_name and tool_name not in agent.allowed_tools:
            err = f"Agente '{agent.id}' non autorizzato ad usare il tool '{tool_name}'."
            self._ops.update_task_step(step["id"], status="failed", error=err, finished_at=_utc_now_iso())
            self._audit.record(
                event_type="permission.violation",
                outcome="denied",
                actor=agent.id,
                severity="warning",
                task_id=task_id,
                target_summary=tool_name,
            )
            self._record_agent_message(
                task_id=task_id,
                step_id=step["id"],
                from_agent=agent.id,
                to_agent="orchestrator",
                message_type="error_report",
                summary=err,
            )
            return {"outcome": "fatal", "error": err, "tainted": False}

        if tool_name:
            spec_risk = resolve_operation_spec(tool_name).risk_level
            if _RISK_RANK[spec_risk] > _RISK_RANK[agent.max_risk_ceiling]:
                err = f"Rischio tool '{spec_risk}' supera il limite '{agent.max_risk_ceiling}' dell'agente '{agent.id}'."
                self._ops.update_task_step(step["id"], status="failed", error=err, finished_at=_utc_now_iso())
                self._audit.record(
                    event_type="permission.violation",
                    outcome="denied",
                    actor=agent.id,
                    severity="warning",
                    task_id=task_id,
                    target_summary=tool_name,
                )
                return {"outcome": "fatal", "error": err, "tainted": False}

        async with semaphore:
            if self._kill_switch.is_active:
                return {"outcome": "kill_switch", "tainted": False}

            attempts = int(step.get("attempts") or 0) + 1
            model_used = await self._resolve_model_for_agent(agent.id, str(step.get("description") or ""))
            self._ops.update_task_step(
                step["id"],
                status="running",
                stage="tool_invoked" if tool_name else "verifying",
                attempts=attempts,
                model_used=model_used,
                started_at=_utc_now_iso(),
                error=None,
            )
            self._emit(
                "agents.step_updated",
                {
                    "task_id": task_id,
                    "step_id": step["id"],
                    "agent_id": agent.id,
                    "status": "running",
                    "model_used": model_used,
                },
            )

            # Step di verifica evidenze reali (Verification Agent senza tool).
            if not tool_name and agent.id == "verification":
                upstream_ids = set(step.get("depends_on") or [])
                upstream = [all_steps_by_id[u] for u in upstream_ids if u in all_steps_by_id]
                verdict = verify_upstream_evidence(upstream)
                self._ops.update_task_step(
                    step["id"],
                    status="completed" if verdict["ok"] else "failed",
                    stage="task_verified" if verdict["ok"] else "verification_failed",
                    output_summary=verdict["summary"],
                    evidence=verdict["summary"],
                    verification_status=verdict["status"],
                    error=None if verdict["ok"] else verdict["summary"],
                    finished_at=_utc_now_iso(),
                )
                self._record_agent_message(
                    task_id=task_id,
                    step_id=step["id"],
                    from_agent="verification",
                    to_agent="personal_assistant" if verdict["ok"] else "orchestrator",
                    message_type="verification_passed" if verdict["ok"] else "correction_request",
                    summary=verdict["summary"],
                    payload=verdict,
                    tainted=task_tainted,
                )
                return {
                    "outcome": "completed" if verdict["ok"] else "needs_correction",
                    "verdict": verdict,
                    "tainted": False,
                }

            # Step organizzativo o di sintesi senza invocazione tool: onesto sullo stato reale a monte.
            if not tool_name:
                upstream_ids = set(step.get("depends_on") or [])
                upstream = [all_steps_by_id[u] for u in upstream_ids if u in all_steps_by_id]
                latest_instr = ""
                cur_task = self._ops.get_task(task_id)
                if cur_task is not None and isinstance(cur_task.get("checkpoint"), dict):
                    latest_instr = str(cur_task["checkpoint"].get("latest_instruction") or "").strip()

                if upstream:
                    failed_up = [s for s in upstream if s.get("status") == "failed"]
                    partial_up = [
                        s for s in upstream
                        if s.get("status") in {"partially_completed", "needs_review", "stale_context"}
                        or s.get("verification_status") in {"partially_completed", "unverified", "failed"}
                    ]
                    if failed_up:
                        details = "; ".join(
                            f"step {s.get('seq')}: {s.get('error') or s.get('output_summary') or 'fallito'}"
                            for s in failed_up[:4]
                        )
                        summary = f"[{agent.name}] Sintesi bloccata da esiti falliti a monte: {details}"
                        step_status = "failed"
                        v_status = "failed"
                        outcome_key = "failed"
                    elif partial_up:
                        details = "; ".join(
                            f"step {s.get('seq')}: {s.get('output_summary') or s.get('status')}"
                            for s in partial_up[:4]
                        )
                        summary = f"[{agent.name}] Esito parziale/non verificato a monte: {details}"
                        step_status = "partially_completed"
                        v_status = "partially_completed"
                        outcome_key = "partially_completed"
                    else:
                        highlights = "; ".join(
                            f"step {s.get('seq')} ({s.get('agent_id')}): {str(s.get('output_summary') or 'ok')[:120]}"
                            for s in upstream[:4]
                        )
                        summary = f"[{agent.name}] Coordinamento basato sugli esiti reali: {highlights}"
                        if latest_instr:
                            summary += f" | Istruzione utente considerata: {latest_instr[:140]}"
                        step_status = "completed"
                        v_status = "evidence_synthesized"
                        outcome_key = "completed"
                else:
                    summary = f"[{agent.name}] Nota di coordinamento registrata (nessun tool eseguito)."
                    if latest_instr:
                        summary += f" Istruzione utente considerata: {latest_instr[:140]}"
                    step_status = "completed"
                    v_status = "not_required"
                    outcome_key = "completed"

                self._ops.update_task_step(
                    step["id"],
                    status=step_status,
                    stage="result_observed" if upstream else "coordinated",
                    output_summary=summary,
                    evidence=summary[:300] if upstream else None,
                    verification_status=v_status,
                    error=summary if step_status == "failed" else None,
                    finished_at=_utc_now_iso(),
                )
                self._record_agent_message(
                    task_id=task_id,
                    step_id=step["id"],
                    from_agent=agent.id,
                    to_agent="orchestrator",
                    message_type="error_report" if step_status == "failed" else "handoff",
                    summary=summary,
                    tainted=task_tainted,
                )
                return {"outcome": outcome_key, "tainted": False, "error": summary if step_status == "failed" else None}

            taint_sources = ("other_agent",) if task_tainted else ()
            try:
                result = await asyncio.wait_for(
                    self._tools.invoke(
                        tool_name,
                        step.get("args") or {},
                        actor=f"agent:{agent.id}",
                        agent_id=agent.id,
                        task_id=task_id,
                        step_id=step["id"],
                        approval_id=approval_id,
                        tainted=task_tainted,
                        taint_sources=taint_sources,
                        reason=f"Task '{task['title']}' — step {step['seq']}: {step['description']}",
                    ),
                    timeout=agent.timeout_seconds,
                )
            except asyncio.TimeoutError:
                err = f"Timeout ({agent.timeout_seconds:.0f}s) durante '{tool_name}'."
                self._ops.update_task_step(step["id"], status="failed", error=err, finished_at=_utc_now_iso())
                self._record_agent_message(
                    task_id=task_id,
                    step_id=step["id"],
                    from_agent=agent.id,
                    to_agent="orchestrator",
                    message_type="error_report",
                    summary=err,
                )
                return {"outcome": "failed", "error": err, "tainted": False}

            if result.tainted:
                self._ops.update_task(task_id, tainted=True)

            if result.status in {"kill_switch_active", "cancelled"} or getattr(result, "cancelled", False):
                err_msg = result.error or "Arrestato dal Kill Switch globale."
                self._ops.update_task_step(
                    step["id"],
                    status="cancelled",
                    stage="kill_switch_active",
                    error=err_msg,
                    output_summary=result.summary,
                    finished_at=_utc_now_iso(),
                )
                return {"outcome": "kill_switch", "error": err_msg, "tainted": result.tainted}

            if result.ok:
                step_status = "partially_completed" if result.status == "partially_completed" else "completed"
                self._ops.update_task_step(
                    step["id"],
                    status=step_status,
                    stage="result_observed",
                    output_summary=result.summary,
                    evidence=result.summary,
                    tainted=result.tainted,
                    verification_status="partially_completed" if step_status == "partially_completed" else "evidence_recorded",
                    finished_at=_utc_now_iso(),
                )
                self._record_agent_message(
                    task_id=task_id,
                    step_id=step["id"],
                    from_agent=agent.id,
                    to_agent="verification",
                    message_type="handoff",
                    summary=result.summary,
                    payload={"tool_name": tool_name, "status": step_status},
                    tainted=result.tainted,
                )
                self._emit(
                    "agents.step_updated",
                    {"task_id": task_id, "step_id": step["id"], "status": step_status, "summary": result.summary},
                )
                return {"outcome": step_status, "tainted": result.tainted}

            if result.requires_ui_confirmation and result.approval_id:
                self._ops.update_task_step(
                    step["id"],
                    status="waiting_approval",
                    stage="awaiting_approval",
                    approval_id=result.approval_id,
                    output_summary=result.summary,
                )
                self._emit(
                    "permissions.approval_requested",
                    {"task_id": task_id, "step_id": step["id"], "tool_name": tool_name, "approval_id": result.approval_id},
                )
                return {"outcome": "waiting_approval", "approval_id": result.approval_id, "tainted": result.tainted}

            # Retry controllato SOLO per step idempotenti.
            failure_category = classify_failure(
                status=result.status,
                error=result.error or result.summary,
                error_code=str(getattr(result, "error_code", "") or ""),
            )
            max_retries = int(step.get("max_retries") or 0)
            if (
                step.get("idempotent")
                and attempts <= max_retries
                and failure_category not in {"permission_denied", "unavailable", "kill_switch"}
            ):
                self._ops.update_task_step(
                    step["id"],
                    status="pending",
                    stage="retry_scheduled",
                    evidence=f"failure_category={failure_category}",
                    error=result.error or result.summary,
                )
                return {"outcome": "retry", "failure_category": failure_category, "tainted": result.tainted}

            err_msg = result.error or result.summary
            self._ops.update_task_step(
                step["id"],
                status="failed",
                stage="failed",
                evidence=f"failure_category={failure_category}: {err_msg[:300]}",
                error=err_msg,
                verification_status="failed",
                finished_at=_utc_now_iso(),
            )
            self._record_agent_message(
                task_id=task_id,
                step_id=step["id"],
                from_agent=agent.id,
                to_agent="orchestrator",
                message_type="error_report",
                summary=err_msg,
                payload={"failure_category": failure_category},
                tainted=result.tainted,
            )
            self._emit("agents.step_updated", {"task_id": task_id, "step_id": step["id"], "status": "failed", "error": err_msg, "failure_category": failure_category})
            return {"outcome": "failed", "failure_category": failure_category, "error": err_msg, "tainted": result.tainted}

    async def execute_task(self, task_id: str, *, approval_id: str | None = None) -> dict[str, Any]:
        """Esegue gli step pendenti del task rispettando DAG, parallelizzazione sicura, taint, allowlist e Kill Switch."""
        task = self._ops.get_task(task_id)
        if task is None:
            raise ValueError(f"Task non trovato: {task_id}")
        if self._kill_switch.is_active:
            kill_msg = "Arrestato dal Kill Switch globale."
            self._mark_active_steps_cancelled(task_id, kill_msg)
            updated = self._ops.update_task(
                task_id,
                status="cancelled",
                error=kill_msg,
                finished_at=_utc_now_iso(),
            )
            return {"task": updated, "steps": self._ops.list_task_steps(task_id)}

        self._pause_flags.discard(task_id)
        self._cancel_flags.discard(task_id)
        self._ops.update_task(task_id, status="running", error=None)
        self._emit("agents.task_updated", {"task_id": task_id, "status": "running", "title": task["title"]})

        task_tainted = bool(task.get("tainted"))
        approval_to_use = approval_id
        current_task = asyncio.current_task()
        if current_task is not None:
            self._running_handles[task_id] = current_task

        semaphore = asyncio.Semaphore(self._max_concurrent)

        try:
            while True:
                if self._kill_switch.is_active:
                    kill_msg = "Arrestato dal Kill Switch globale."
                    self._mark_active_steps_cancelled(task_id, kill_msg)
                    self._ops.update_task(task_id, status="cancelled", error=kill_msg, finished_at=_utc_now_iso())
                    break
                if task_id in self._cancel_flags:
                    self._mark_active_steps_cancelled(task_id, "Task annullato.")
                    self._ops.update_task(task_id, status="cancelled", finished_at=_utc_now_iso())
                    break
                if task_id in self._pause_flags:
                    self._ops.update_task(task_id, status="paused")
                    break

                # Rilegge e riconosce eventuali live_instructions iniettate durante l'esecuzione.
                fresh_task = self._ops.get_task(task_id)
                if fresh_task is not None:
                    task = fresh_task
                    cp = fresh_task.get("checkpoint") if isinstance(fresh_task.get("checkpoint"), dict) else {}
                    live_list = list(cp.get("live_instructions") or [])
                    consumed = int(cp.get("consumed_instruction_count") or 0)
                    if len(live_list) > consumed:
                        newest = live_list[consumed:]
                        latest_text = str(newest[-1].get("text") or "") if isinstance(newest[-1], dict) else str(newest[-1])
                        merged_cp = self._merge_checkpoint(
                            task_id,
                            {
                                "consumed_instruction_count": len(live_list),
                                "last_acknowledged_instruction": latest_text[:500],
                            },
                        )
                        self._ops.update_task(task_id, checkpoint=merged_cp)
                        self._record_agent_message(
                            task_id=task_id,
                            step_id=None,
                            from_agent="orchestrator",
                            to_agent="personal_assistant",
                            message_type="instruction_acknowledged",
                            summary=f"Istruzione live acquisita ({len(newest)} nuove): {latest_text[:180]}",
                            payload={"consumed_instruction_count": len(live_list)},
                        )
                        self._emit(
                            "agents.task_updated",
                            {
                                "task_id": task_id,
                                "status": "running",
                                "instruction_acknowledged": latest_text[:200],
                            },
                        )

                steps = self._ops.list_task_steps(task_id)
                by_id = {s["id"]: s for s in steps}
                ready = [
                    s
                    for s in steps
                    if s["status"] in {"pending", "waiting_approval"}
                    and all(by_id.get(dep, {}).get("status") == "completed" for dep in (s.get("depends_on") or []))
                ]
                if not ready:
                    if any(s["status"] == "failed" or s.get("verification_status") == "failed" for s in steps):
                        updated = self._ops.update_task(task_id, status="failed", finished_at=_utc_now_iso())
                        self._record_task_experience(updated, steps)
                        self._emit("tasks.failed", {"task_id": task_id, "title": task["title"]})
                    elif any(s["status"] == "waiting_approval" for s in steps):
                        self._ops.update_task(task_id, status="waiting_approval")
                    elif any(s["status"] in {"partially_completed", "stale_context", "needs_review"} for s in steps):
                        summary = "Completamento parziale: alcuni step richiedono verifica o non sono confermati."
                        updated = self._ops.update_task(task_id, status="partially_completed", result_summary=summary, finished_at=_utc_now_iso())
                        self._record_task_experience(updated, steps)
                        self._emit("agents.task_updated", {"task_id": task_id, "status": "partially_completed", "summary": summary})
                    elif all(s["status"] in {"completed", "skipped"} for s in steps):
                        summary = f"Completati {len(steps)} step."
                        updated = self._ops.update_task(task_id, status="completed", result_summary=summary, finished_at=_utc_now_iso())
                        self._record_task_experience(updated, steps)
                        self._emit("tasks.completed", {"task_id": task_id, "title": task["title"], "summary": summary})
                    else:
                        self._ops.update_task(task_id, status="paused", error="Dipendenze bloccate o non completate.")
                    break

                # Determina batch eseguibile: step read-only indipendenti girano in parallelo!
                batch: list[dict[str, Any]] = []
                if len(ready) == 1 or approval_to_use is not None:
                    batch = [ready[0]]
                else:
                    for candidate in ready:
                        tname = str(candidate.get("tool_name") or "").strip().lower()
                        if tname in MUTATING_SERIAL_TOOLS:
                            if not batch:
                                batch = [candidate]
                            break
                        if candidate.get("status") == "waiting_approval":
                            if not batch:
                                batch = [candidate]
                            break
                        batch.append(candidate)
                        if len(batch) >= self._max_concurrent:
                            break

                coros = []
                for idx, st in enumerate(batch):
                    step_appr = approval_to_use if idx == 0 and approval_to_use else None
                    coros.append(
                        self._run_single_step(
                            task=task,
                            step=st,
                            all_steps_by_id=by_id,
                            task_tainted=task_tainted,
                            approval_id=step_appr,
                            semaphore=semaphore,
                        )
                    )
                approval_to_use = None

                results = await asyncio.gather(*coros)
                stop_loop = False
                for st, res in zip(batch, results):
                    if res.get("tainted"):
                        task_tainted = True
                    outcome = res.get("outcome")
                    if outcome == "kill_switch":
                        kill_msg = "Arrestato dal Kill Switch globale."
                        self._mark_active_steps_cancelled(task_id, kill_msg)
                        self._ops.update_task(task_id, status="cancelled", error=kill_msg, finished_at=_utc_now_iso())
                        stop_loop = True
                        break
                    if outcome == "waiting_approval":
                        self._ops.update_task(
                            task_id,
                            status="waiting_approval",
                            checkpoint=self._merge_checkpoint(
                                task_id,
                                {"awaiting_step": st["id"], "approval_id": res.get("approval_id")},
                            ),
                        )
                        stop_loop = True
                        break
                    if outcome == "fatal":
                        self._ops.update_task(task_id, status="failed", error=res.get("error"), finished_at=_utc_now_iso())
                        stop_loop = True
                        break
                    if outcome == "needs_correction":
                        verdict = res.get("verdict") or {}
                        target_id = verdict.get("correction_target")
                        target = by_id.get(target_id) if target_id else None
                        cycle = int(st.get("correction_cycle") or 0)
                        if (
                            target is not None
                            and target.get("idempotent")
                            and cycle < self._max_correction_cycles
                        ):
                            self._ops.update_task_step(target["id"], status="pending", error=None)
                            self._ops.update_task_step(
                                st["id"],
                                status="pending",
                                correction_cycle=cycle + 1,
                                verification_status="correction_scheduled",
                            )
                        else:
                            self._ops.update_task(
                                task_id,
                                status="failed",
                                error=verdict.get("summary") or "Verifica fallita.",
                                finished_at=_utc_now_iso(),
                            )
                            stop_loop = True
                            break
                    elif outcome == "failed":
                        self._ops.update_task(
                            task_id,
                            status="failed",
                            error=res.get("error") or "Step fallito.",
                            finished_at=_utc_now_iso(),
                        )
                        self._emit("tasks.failed", {"task_id": task_id, "title": task["title"], "error": res.get("error")})
                        stop_loop = True
                        break
                    elif outcome in {"completed", "partially_completed"}:
                        self._ops.update_task(
                            task_id,
                            checkpoint=self._merge_checkpoint(
                                task_id,
                                {"last_completed_step": st["id"], "seq": st["seq"]},
                            ),
                        )

                if stop_loop:
                    break
        except asyncio.CancelledError:
            if self._kill_switch.is_active or task_id in self._cancel_flags:
                cancel_msg = "Arrestato dal Kill Switch globale." if self._kill_switch.is_active else "Esecuzione annullata."
                self._mark_active_steps_cancelled(task_id, cancel_msg)
                self._ops.update_task(task_id, status="cancelled", error=cancel_msg, finished_at=_utc_now_iso())
            else:
                self._ops.update_task(task_id, status="paused", error="Esecuzione interrotta.")
        finally:
            self._running_handles.pop(task_id, None)

        final_task = self._ops.get_task(task_id)
        final_steps = self._ops.list_task_steps(task_id)
        self._record_task_experience(final_task, final_steps)
        raw_status = str(final_task["status"]) if final_task else "unknown"
        canonical_map = {
            "completed": "succeeded",
            "waiting_approval": "awaiting_permission",
            "partially_completed": "partially_completed",
            "failed": "failed",
            "cancelled": "cancelled",
            "running": "running",
            "pending": "planned",
        }
        self._emit(
            "agents.task_updated",
            {
                "task_id": task_id,
                "status": raw_status,
                "canonical_status": canonical_map.get(raw_status, "needs_review"),
            },
        )
        return {"task": final_task, "steps": final_steps}
