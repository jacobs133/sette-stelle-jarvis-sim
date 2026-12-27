"""Test suite per JARVIS v0.4.0 F5: 7 agenti specializzati, DAG persistente, taint e pause/resume approvazioni."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from app.agents.orchestrator import TaskOrchestrator
from app.events.bus import EventBus
from app.ops_store.repository import OperationsStore
from app.routing.hardware import LocalHardwareMonitor
from app.security.audit import AuditService
from app.security.path_guard import PathGuard
from app.security.permissions import PermissionManager
from app.tools.engine import ToolExecutionEngine
from app.tools.fs_tools import build_fs_tools
from app.tools.lifecycle import KillSwitchController
from app.tools.registry import ToolRegistry
from app.tools.system_tools import build_system_tools


def _build_stack(tmp: Path):
    allowed = tmp / "ws"
    allowed.mkdir()
    ops = OperationsStore(data_dir=tmp / "data")
    bus = EventBus()
    audit = AuditService(ops_store=ops, event_bus=bus)
    pg = PathGuard(allowed_roots=[allowed])
    pm = PermissionManager(ops_store=ops, audit=audit, path_guard=pg, event_bus=bus)
    pm.update_policy(scope="filesystem", decision="allow", requires_confirmation=False, actor="user_ui")
    ks = KillSwitchController(audit=audit, event_bus=bus)
    reg = ToolRegistry()
    for t in build_fs_tools(pg):
        reg.register(t)
    for t in build_system_tools(LocalHardwareMonitor(), ks):
        reg.register(t)
    engine = ToolExecutionEngine(registry=reg, permission_manager=pm, kill_switch=ks, ops_store=ops, audit=audit, event_bus=bus)
    orch = TaskOrchestrator(ops_store=ops, tool_engine=engine, kill_switch=ks, audit=audit, event_bus=bus)
    return orch, pm, ks, ops, allowed


def test_seven_specialists_and_dag_completion() -> None:
    with tempfile.TemporaryDirectory() as d:
        orch, _pm, _ks, ops, _allowed = _build_stack(Path(d))
        try:
            agents = orch.list_agents()
            assert len(agents) == 7
            created = orch.create_task(title="Check sistema", goal="Controlla stato sistema e processi")
            res = asyncio.run(orch.execute_task(created["task"]["id"]))
            assert res["task"]["status"] == "completed"
            assert all(s["status"] == "completed" for s in res["steps"])
        finally:
            ops.close()


def test_agent_allowlist_and_high_approval_pause_resume() -> None:
    with tempfile.TemporaryDirectory() as d:
        orch, pm, _ks, ops, allowed = _build_stack(Path(d))
        f = allowed / "tmp.txt"
        f.write_text("contenuto", encoding="utf-8")
        try:
            # L'agente planning NON può invocare fs.delete
            bad = orch.create_task(
                title="Escalation",
                goal="Tentativo non consentito",
                steps=[{"agent_id": "planning", "description": "bad", "tool_name": "fs.delete", "args": {"path": str(f)}}],
            )
            bad_res = asyncio.run(orch.execute_task(bad["task"]["id"]))
            assert bad_res["task"]["status"] == "failed"
            assert f.exists()

            # L'agente system può richiedere fs.delete ma il task si mette in waiting_approval
            t = orch.create_task(
                title="Elimina file",
                goal="Elimina tmp.txt dopo conferma",
                steps=[{"agent_id": "system", "description": "delete", "tool_name": "fs.delete", "args": {"path": str(f)}}],
            )
            paused = asyncio.run(orch.execute_task(t["task"]["id"]))
            assert paused["task"]["status"] == "waiting_approval"
            approval_id = paused["steps"][0]["approval_id"]
            assert approval_id and f.exists()

            pm.decide_approval(approval_id, approve=True, channel="ui", decided_by="user_ui")
            done = asyncio.run(orch.execute_task(t["task"]["id"], approval_id=approval_id))
            assert done["task"]["status"] == "completed"
            assert not f.exists()
        finally:
            ops.close()
