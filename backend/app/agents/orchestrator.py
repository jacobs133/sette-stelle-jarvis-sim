"""Task Orchestrator persistente su operations.db con DAG, checkpoint e Kill Switch (JARVIS v0.4.0 F5)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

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


class TaskOrchestrator:
    """Esegue task multi-step persistenti delegando ai 7 agenti specializzati."""

    def __init__(
        self,
        *,
        ops_store: OperationsStore | NoOpOperationsStore,
        tool_engine: ToolExecutionEngine,
        kill_switch: KillSwitchController,
        audit: AuditService,
        event_bus: EventBus | None = None,
        lease_coordinator: GpuLeaseCoordinator | None = None,
    ) -> None:
        self._ops = ops_store
        self._tools = tool_engine
        self._kill_switch = kill_switch
        self._audit = audit
        self._event_bus = event_bus
        self._leases = lease_coordinator
        self._agents = build_specialist_registry()
        self._running_handles: dict[str, asyncio.Task[Any]] = {}
        self._pause_flags: set[str] = set()
        self._cancel_flags: set[str] = set()

        self._kill_switch.register_hook("task_orchestrator", self._on_kill_switch)

    def _on_kill_switch(self, reason: str) -> None:
        for task_id in list(self._running_handles.keys()):
            self._cancel_flags.add(task_id)
            h = self._running_handles.get(task_id)
            if h is not None and not h.done():
                h.cancel()
            self._ops.update_task(task_id, status="paused", error=f"Fermato dal Kill Switch: {reason}")
            self._emit("agents.task_updated", {"task_id": task_id, "status": "paused", "reason": reason})

    def _emit(self, event_type: str, payload: Mapping[str, Any]) -> None:
        if self._event_bus is not None:
            try:
                self._event_bus.publish(event_type, dict(payload))
            except Exception:
                pass

    def list_agents(self) -> list[dict[str, Any]]:
        tasks = self._ops.list_tasks(status="running", limit=100)
        counts: dict[str, int] = {}
        for t in tasks:
            for st in self._ops.list_task_steps(t["id"]):
                if st.get("status") == "running":
                    aid = str(st.get("agent_id") or "")
                    counts[aid] = counts.get(aid, 0) + 1
        out: list[dict[str, Any]] = []
        for aid, spec in self._agents.items():
            cnt = counts.get(aid, 0)
            out.append(spec.to_dict(active_tasks=cnt, status="busy" if cnt > 0 else "idle"))
        return out

    def _build_default_plan(self, goal: str, *, origin: str = "user") -> list[dict[str, Any]]:
        """Genera un piano deterministico reale basato sull'obiettivo senza simulare LLM."""
        lower = goal.lower()
        steps: list[dict[str, Any]] = []
        s1_id = str(uuid.uuid4())
        steps.append(
            {
                "id": s1_id,
                "seq": 1,
                "agent_id": "planning",
                "description": f"Analisi obiettivo e verifica risorse locali: {goal[:120]}",
                "tool_name": "system.read",
                "args": {},
                "depends_on": [],
                "idempotent": True,
            }
        )
        prev_id = s1_id
        seq = 2

        if any(k in lower for k in ("ricorda", "memoria", "memory", "preferenz")):
            sid = str(uuid.uuid4())
            steps.append(
                {
                    "id": sid,
                    "seq": seq,
                    "agent_id": "memory",
                    "description": "Recupero contesto pertinente dalla memoria personale locale",
                    "tool_name": "memory.read",
                    "args": {"query": goal[:160], "limit": 6},
                    "depends_on": [prev_id],
                    "idempotent": True,
                }
            )
            prev_id = sid
            seq += 1

        if any(k in lower for k in ("process", "cpu", "ram", "sistema", "pc")):
            sid = str(uuid.uuid4())
            steps.append(
                {
                    "id": sid,
                    "seq": seq,
                    "agent_id": "system",
                    "description": "Raccolta processi e risorse di sistema locali",
                    "tool_name": "system.process_list",
                    "args": {"limit": 15},
                    "depends_on": [prev_id],
                    "idempotent": True,
                }
            )
            prev_id = sid
            seq += 1

        ver_id = str(uuid.uuid4())
        steps.append(
            {
                "id": ver_id,
                "seq": seq,
                "agent_id": "verification",
                "description": "Verifica finale integrità e coerenza dei risultati",
                "tool_name": "system.read",
                "args": {},
                "depends_on": [prev_id],
                "idempotent": True,
            }
        )
        _ = origin
        return steps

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
                "budget": {"max_steps": 20, "max_retries_per_step": 1},
            }
        )
        plan_steps = steps if steps else self._build_default_plan(goal, origin=origin)
        created_steps: list[dict[str, Any]] = []
        id_map: dict[str, str] = {}
        for idx, raw_step in enumerate(plan_steps[:20], start=1):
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
        return {"task": task, "steps": steps, "invocations": invocations}

    def pause_task(self, task_id: str) -> dict[str, Any] | None:
        task = self._ops.get_task(task_id)
        if task is None:
            return None
        self._pause_flags.add(task_id)
        updated = self._ops.update_task(task_id, status="paused")
        self._emit("agents.task_updated", {"task_id": task_id, "status": "paused"})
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
                self._ops.update_task_step(st["id"], status="cancelled", finished_at=_utc_now_iso())
        updated = self._ops.update_task(task_id, status="cancelled", finished_at=_utc_now_iso())
        self._audit.record(event_type="agent.task_cancelled", outcome="cancelled", actor="user_ui", task_id=task_id, target_summary=task["title"])
        self._emit("agents.task_updated", {"task_id": task_id, "status": "cancelled"})
        return updated

    async def execute_task(self, task_id: str, *, approval_id: str | None = None) -> dict[str, Any]:
        """Esegue gli step pendenti del task rispettando DAG, taint, allowlist e Kill Switch."""
        task = self._ops.get_task(task_id)
        if task is None:
            raise ValueError(f"Task non trovato: {task_id}")
        if self._kill_switch.is_active:
            updated = self._ops.update_task(task_id, status="paused", error="Kill Switch globale attivo.")
            return {"task": updated, "steps": self._ops.list_task_steps(task_id)}

        self._pause_flags.discard(task_id)
        self._cancel_flags.discard(task_id)
        self._ops.update_task(task_id, status="running", error=None)
        self._emit("agents.task_updated", {"task_id": task_id, "status": "running"})

        task_tainted = bool(task.get("tainted"))
        approval_to_use = approval_id
        current_task = asyncio.current_task()
        if current_task is not None:
            self._running_handles[task_id] = current_task

        try:
            while True:
                if self._kill_switch.is_active:
                    self._ops.update_task(task_id, status="paused", error="Interrotto da Kill Switch globale.")
                    break
                if task_id in self._cancel_flags:
                    self._ops.update_task(task_id, status="cancelled", finished_at=_utc_now_iso())
                    break
                if task_id in self._pause_flags:
                    self._ops.update_task(task_id, status="paused")
                    break

                steps = self._ops.list_task_steps(task_id)
                by_id = {s["id"]: s for s in steps}
                ready = [
                    s
                    for s in steps
                    if s["status"] in {"pending", "waiting_approval"}
                    and all(by_id.get(dep, {}).get("status") == "completed" for dep in (s.get("depends_on") or []))
                ]
                if not ready:
                    if any(s["status"] == "failed" for s in steps):
                        self._ops.update_task(task_id, status="failed", finished_at=_utc_now_iso())
                    elif any(s["status"] == "waiting_approval" for s in steps):
                        self._ops.update_task(task_id, status="waiting_approval")
                    elif all(s["status"] in {"completed", "skipped"} for s in steps):
                        summary = f"Completati {len(steps)} step."
                        self._ops.update_task(task_id, status="completed", result_summary=summary, finished_at=_utc_now_iso())
                    else:
                        self._ops.update_task(task_id, status="paused", error="Dipendenze bloccate o non completate.")
                    break

                step = ready[0]
                agent = self._agents.get(step["agent_id"]) or self._agents["personal_assistant"]
                tool_name = str(step.get("tool_name") or "").strip().lower()

                # Sicurezza non negoziabile: verifica allowlist e ceiling dell'agente lato backend.
                if tool_name and tool_name not in agent.allowed_tools:
                    err = f"Agente '{agent.id}' non autorizzato ad usare il tool '{tool_name}'."
                    self._ops.update_task_step(step["id"], status="failed", error=err, finished_at=_utc_now_iso())
                    self._ops.update_task(task_id, status="failed", error=err, finished_at=_utc_now_iso())
                    self._audit.record(event_type="permission.violation", outcome="denied", actor=agent.id, severity="warning", task_id=task_id, target_summary=tool_name)
                    break

                if tool_name:
                    spec_risk = resolve_operation_spec(tool_name).risk_level
                    if _RISK_RANK[spec_risk] > _RISK_RANK[agent.max_risk_ceiling]:
                        err = f"Rischio tool '{spec_risk}' supera il limite '{agent.max_risk_ceiling}' dell'agente '{agent.id}'."
                        self._ops.update_task_step(step["id"], status="failed", error=err, finished_at=_utc_now_iso())
                        self._ops.update_task(task_id, status="failed", error=err, finished_at=_utc_now_iso())
                        break

                attempts = int(step.get("attempts") or 0) + 1
                self._ops.update_task_step(step["id"], status="running", attempts=attempts, started_at=_utc_now_iso(), error=None)
                self._emit("agents.step_updated", {"task_id": task_id, "step_id": step["id"], "agent_id": agent.id, "status": "running"})

                if not tool_name:
                    # Step puramente organizzativo/verifica senza invocazione tool
                    self._ops.update_task_step(
                        step["id"],
                        status="completed",
                        output_summary=f"[{agent.name}] Step registrato e verificato.",
                        finished_at=_utc_now_iso(),
                    )
                    self._ops.update_task(task_id, checkpoint={"last_completed_step": step["id"], "seq": step["seq"]})
                    continue

                taint_sources = ("other_agent",) if task_tainted else ()
                step_approval = approval_to_use if step.get("status") == "waiting_approval" or approval_to_use else None
                result = await self._tools.invoke(
                    tool_name,
                    step.get("args") or {},
                    actor=f"agent:{agent.id}",
                    agent_id=agent.id,
                    task_id=task_id,
                    step_id=step["id"],
                    approval_id=step_approval,
                    tainted=task_tainted,
                    taint_sources=taint_sources,
                    reason=f"Task '{task['title']}' — step {step['seq']}: {step['description']}",
                )
                # L'approvazione monouso non va riutilizzata su step successivi.
                approval_to_use = None

                if result.tainted:
                    task_tainted = True
                    self._ops.update_task(task_id, tainted=True)

                if result.ok:
                    self._ops.update_task_step(
                        step["id"],
                        status="completed",
                        output_summary=result.summary,
                        tainted=result.tainted,
                        finished_at=_utc_now_iso(),
                    )
                    self._ops.update_task(task_id, checkpoint={"last_completed_step": step["id"], "seq": step["seq"]})
                    self._emit("agents.step_updated", {"task_id": task_id, "step_id": step["id"], "status": "completed", "summary": result.summary})
                    continue

                if result.requires_ui_confirmation and result.approval_id:
                    self._ops.update_task_step(
                        step["id"],
                        status="waiting_approval",
                        approval_id=result.approval_id,
                        output_summary=result.summary,
                    )
                    self._ops.update_task(task_id, status="waiting_approval", checkpoint={"awaiting_step": step["id"], "approval_id": result.approval_id})
                    self._emit("agents.task_updated", {"task_id": task_id, "status": "waiting_approval", "approval_id": result.approval_id})
                    break

                # Retry controllato SOLO per step idempotenti.
                max_retries = int(step.get("max_retries") or 0)
                if step.get("idempotent") and attempts <= max_retries and result.status not in {"denied", "unavailable", "kill_switch_active"}:
                    self._ops.update_task_step(step["id"], status="pending", error=result.error or result.summary)
                    continue

                self._ops.update_task_step(
                    step["id"],
                    status="failed",
                    error=result.error or result.summary,
                    finished_at=_utc_now_iso(),
                )
                self._ops.update_task(task_id, status="failed", error=result.error or result.summary, finished_at=_utc_now_iso())
                self._emit("agents.step_updated", {"task_id": task_id, "step_id": step["id"], "status": "failed", "error": result.error or result.summary})
                break
        except asyncio.CancelledError:
            self._ops.update_task(task_id, status="paused", error="Esecuzione interrotta.")
        finally:
            self._running_handles.pop(task_id, None)

        final_task = self._ops.get_task(task_id)
        final_steps = self._ops.list_task_steps(task_id)
        self._emit("agents.task_updated", {"task_id": task_id, "status": final_task["status"] if final_task else "unknown"})
        return {"task": final_task, "steps": final_steps}
