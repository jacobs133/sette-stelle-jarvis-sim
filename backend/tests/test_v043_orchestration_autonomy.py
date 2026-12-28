"""Test automatici stdlib per JARVIS v0.4.3 — Intelligent Orchestration & Computer Autonomy."""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import types

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

try:
    import starlette  # noqa: F401
except ModuleNotFoundError:
    _st = types.ModuleType("starlette")
    _mw = types.ModuleType("starlette.middleware")
    _mwb = types.ModuleType("starlette.middleware.base")

    class _BaseHTTPMiddleware:  # pragma: no cover - stub for stdlib test runner
        def __init__(self, app, *args, **kwargs):
            self.app = app

    _mwb.BaseHTTPMiddleware = _BaseHTTPMiddleware  # type: ignore[attr-defined]
    _req = types.ModuleType("starlette.requests")
    _req.Request = object  # type: ignore[attr-defined]
    _resp = types.ModuleType("starlette.responses")
    _resp.JSONResponse = dict  # type: ignore[attr-defined]
    _resp.Response = object  # type: ignore[attr-defined]
    _st_types = types.ModuleType("starlette.types")
    _st_types.ASGIApp = object  # type: ignore[attr-defined]
    sys.modules.update(
        {
            "starlette": _st,
            "starlette.middleware": _mw,
            "starlette.middleware.base": _mwb,
            "starlette.requests": _req,
            "starlette.responses": _resp,
            "starlette.types": _st_types,
        }
    )

try:
    import httpx  # noqa: F401
except ModuleNotFoundError:
    _httpx = types.ModuleType("httpx")
    _httpx.AsyncClient = object  # type: ignore[attr-defined]
    _httpx.HTTPError = Exception  # type: ignore[attr-defined]
    _httpx.TimeoutException = TimeoutError  # type: ignore[attr-defined]
    _httpx.ConnectError = ConnectionError  # type: ignore[attr-defined]
    sys.modules["httpx"] = _httpx

from app.agents.intelligent_orchestrator import (  # noqa: E402
    select_specialist_strategy,
    verify_upstream_evidence,
)
from app.agents.orchestrator import TaskOrchestrator  # noqa: E402
from app.agents.specialists import build_specialist_registry  # noqa: E402
from app.ops_store.repository import OperationsStore  # noqa: E402
from app.ops_store.schema import OPERATIONS_SCHEMA_VERSION  # noqa: E402
from app.security.audit import AuditService  # noqa: E402
from app.security.path_guard import PathGuard  # noqa: E402
from app.security.permissions import PermissionManager, resolve_operation_spec  # noqa: E402
from app.tools.base import ToolAdapter, ToolContext, ToolResult, ToolSpec  # noqa: E402
from app.tools.computer_autonomy import (  # noqa: E402
    AppActionTool,
    ClipboardTool,
    FileOrganizeTool,
    FindDuplicatesTool,
    _validate_https_url,
)
from app.tools.engine import ToolExecutionEngine  # noqa: E402
from app.tools.lifecycle import KillSwitchController  # noqa: E402
from app.tools.registry import ToolRegistry  # noqa: E402


class _FakeReadTool(ToolAdapter):
    def __init__(self, name: str, *, delay: float = 0.02, tainted: bool = False, ok: bool = True, summary: str = "dati ok"):
        self._delay = delay
        self._tainted = tainted
        self._ok = ok
        self._summary = summary
        self._calls = 0
        self._spec = ToolSpec(name=name, title=name, description="fake", category="system", read_only=True, idempotent=True)

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    async def execute(self, args, ctx: ToolContext) -> ToolResult:
        self._calls += 1
        if self._delay:
            await asyncio.sleep(self._delay)
        return ToolResult(
            ok=self._ok,
            tool_name=self.spec.name,
            status="succeeded" if self._ok else "failed",
            summary=self._summary,
            error=None if self._ok else "errore simulato",
            tainted=self._tainted,
            taint_sources=("web",) if self._tainted else (),
            data={"calls": self._calls},
        )


class _StubRouter:
    async def route_request(self, *, message: str, input_mode: str = "text", record_log: bool = False):
        class _Decision:
            selected_model = "qwen2.5:7b-test"

        return _Decision()


class TestIntelligentStrategySelection(unittest.TestCase):
    def test_five_scenarios_select_minimal_appropriate_team(self) -> None:
        direct = select_specialist_strategy("ciao come va")
        self.assertIn(direct.mode, {"direct", "single_specialist"})
        self.assertEqual(direct.selected_agents, ("personal_assistant",))

        research = select_specialist_strategy("cerca online le novità di Python 3.13")
        self.assertIn("research", research.selected_agents)

        coding = select_specialist_strategy("analizza il bug nel repository e esegui i test")
        self.assertIn("coding", coding.selected_agents)

        sys_check = select_specialist_strategy("controlla RAM, CPU e processi attivi del pc")
        self.assertIn("system", sys_check.selected_agents)

        multi = select_specialist_strategy("ricerca online una libreria, analizza il codice del repository e pianifica il progetto")
        self.assertIn(multi.mode, {"multi_specialist", "full_plan"})
        self.assertGreaterEqual(len(multi.selected_agents), 3)

    def test_verify_upstream_evidence_catches_empty_or_failed_step(self) -> None:
        empty_verdict = verify_upstream_evidence(
            [{"id": "s1", "seq": 1, "agent_id": "system", "status": "completed", "tool_name": "system.read", "output_summary": ""}]
        )
        self.assertFalse(empty_verdict["ok"])
        self.assertEqual(empty_verdict["correction_target"], "s1")

        failed_verdict = verify_upstream_evidence(
            [{"id": "s2", "seq": 2, "agent_id": "system", "status": "failed", "tool_name": "system.read", "output_summary": "x"}]
        )
        self.assertFalse(failed_verdict["ok"])
        self.assertEqual(failed_verdict["correction_target"], "s2")

        ok_verdict = verify_upstream_evidence(
            [{"id": "s3", "seq": 3, "agent_id": "system", "status": "completed", "tool_name": "system.read", "output_summary": "RAM disponibile 16 GB"}]
        )
        self.assertTrue(ok_verdict["ok"])
        self.assertEqual(ok_verdict["status"], "verified")

    def test_specialists_allowlists_and_risk_ceilings_are_consistent(self) -> None:
        reg = build_specialist_registry()
        self.assertEqual(len(reg), 7)
        rank = {"low": 0, "medium": 1, "high": 2}
        for spec in reg.values():
            self.assertTrue(spec.system_prompt.strip())
            self.assertGreaterEqual(len(spec.objectives), 1)
            self.assertGreaterEqual(len(spec.collaboration_rules), 1)
            for tool_name in spec.allowed_tools:
                op_risk = resolve_operation_spec(tool_name).risk_level
                self.assertLessEqual(
                    rank[op_risk],
                    rank[spec.max_risk_ceiling],
                    f"{spec.id} includes {tool_name} ({op_risk}) above ceiling {spec.max_risk_ceiling}",
                )


class TestOrchestratorAndOpsV4(unittest.TestCase):
    def _setup_env(self, tmpdir: str):
        data_dir = Path(tmpdir)
        ops = OperationsStore(data_dir=data_dir)
        audit = AuditService(ops_store=ops)
        pg = PathGuard(allowed_roots=[tmpdir])
        pm = PermissionManager(ops_store=ops, audit=audit, path_guard=pg, internet_enabled=True, default_confirmations=True)
        ks = KillSwitchController(audit=audit)
        registry = ToolRegistry()
        registry.register(_FakeReadTool("system.read", delay=0.05, summary="RAM OK 16GB"))
        registry.register(_FakeReadTool("system.process_list", delay=0.05, summary="12 processi"))
        registry.register(_FakeReadTool("web.search", delay=0.01, tainted=True, summary="risultati web"))
        registry.register(_FakeReadTool("os.close_app", delay=0.0, summary="chiusura"))
        engine = ToolExecutionEngine(registry=registry, permission_manager=pm, kill_switch=ks, ops_store=ops, audit=audit)
        orch = TaskOrchestrator(
            ops_store=ops,
            tool_engine=engine,
            kill_switch=ks,
            audit=audit,
            model_router=_StubRouter(),
            max_concurrent_steps=3,
            max_correction_cycles=2,
        )
        return ops, pm, ks, orch

    def test_ops_v4_schema_and_parallel_execution_with_messages_and_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ops, _pm, _ks, orch = self._setup_env(tmpdir)
            try:
                self.assertEqual(OPERATIONS_SCHEMA_VERSION, 4)
                created = orch.create_task(
                    title="Controllo parallelo PC",
                    goal="Leggi sistema e processi in parallelo poi verifica",
                    steps=[
                        {"id": "a", "seq": 1, "agent_id": "system", "description": "Stato sistema", "tool_name": "system.read"},
                        {"id": "b", "seq": 2, "agent_id": "system", "description": "Processi", "tool_name": "system.process_list"},
                        {
                            "id": "v",
                            "seq": 3,
                            "agent_id": "verification",
                            "description": "Verifica evidenze",
                            "depends_on": ["a", "b"],
                        },
                    ],
                )
                result = asyncio.run(orch.execute_task(created["task"]["id"]))
                self.assertEqual(result["task"]["status"], "completed")
                self.assertTrue(all(s["model_used"] == "qwen2.5:7b-test" for s in result["steps"]))
                ver_step = [s for s in result["steps"] if s["agent_id"] == "verification"][0]
                self.assertEqual(ver_step["verification_status"], "verified")

                detail = orch.get_task_detail(created["task"]["id"])
                self.assertIsNotNone(detail)
                self.assertGreaterEqual(len(detail["messages"]), 3)
                stats = ops.stats()
                self.assertGreaterEqual(stats["agent_messages"], 3)
            finally:
                ops.close()

    def test_taint_propagation_and_high_risk_requires_approval(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ops, pm, _ks, orch = self._setup_env(tmpdir)
            try:
                # 1. Default policy sul scope 'web' blocca web.search finché non autorizzato esplicitamente.
                t_web = orch.create_task(
                    title="Web blocked",
                    goal="Cerca online",
                    steps=[{"id": "w", "seq": 1, "agent_id": "research", "description": "Ricerca", "tool_name": "web.search"}],
                )
                r_web = asyncio.run(orch.execute_task(t_web["task"]["id"]))
                self.assertEqual(r_web["task"]["status"], "failed")
                self.assertIn("web", (r_web["task"]["error"] or "").lower())

                # 2. Se un tool eseguito restituisce dati tainted, il task viene marcato tainted=True.
                orch._tools.registry.register(_FakeReadTool("system.read", delay=0.01, tainted=True, summary="fonte esterna"))
                t1 = orch.create_task(
                    title="Taint propagation",
                    goal="Leggi sorgente esterna",
                    steps=[{"id": "s", "seq": 1, "agent_id": "system", "description": "Leggi", "tool_name": "system.read"}],
                )
                r1 = asyncio.run(orch.execute_task(t1["task"]["id"]))
                self.assertEqual(r1["task"]["status"], "completed")
                self.assertTrue(r1["task"]["tainted"])

                # 3. Operazioni HIGH (os.close_app) richiedono SEMPRE conferma GUI anche se default_confirmations=False.
                pm._default_confirmations = False
                t2 = orch.create_task(
                    title="Close HIGH",
                    goal="Chiudi app",
                    steps=[{"id": "c", "seq": 1, "agent_id": "system", "description": "Chiudi", "tool_name": "os.close_app", "args": {"app": "notepad"}}],
                )
                r2 = asyncio.run(orch.execute_task(t2["task"]["id"]))
                self.assertEqual(r2["task"]["status"], "waiting_approval")
            finally:
                ops.close()

    def test_allowlist_violation_blocked_and_kill_switch_stops_task(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ops, _pm, ks, orch = self._setup_env(tmpdir)
            try:
                t_bad = orch.create_task(
                    title="Violazione allowlist",
                    goal="Memory agent prova a chiudere app",
                    steps=[{"id": "x", "seq": 1, "agent_id": "memory", "description": "Non permesso", "tool_name": "os.close_app"}],
                )
                r_bad = asyncio.run(orch.execute_task(t_bad["task"]["id"]))
                self.assertEqual(r_bad["task"]["status"], "failed")
                self.assertIn("non autorizzato", (r_bad["task"]["error"] or "").lower())

                asyncio.run(ks.trigger(reason="test emergency"))
                t_ks = orch.create_task(
                    title="Bloccato da Kill Switch",
                    goal="Stato",
                    steps=[{"id": "s", "seq": 1, "agent_id": "system", "description": "Leggi", "tool_name": "system.read"}],
                )
                r_ks = asyncio.run(orch.execute_task(t_ks["task"]["id"]))
                self.assertEqual(r_ks["task"]["status"], "paused")
            finally:
                ops.close()


class TestComputerAutonomySecurity(unittest.TestCase):
    def test_url_validation_blocks_http_and_private_hosts(self) -> None:
        self.assertEqual(_validate_https_url("https://example.com/docs"), "https://example.com/docs")
        for bad in ("http://example.com", "https://127.0.0.1/admin", "https://localhost:3000", "javascript:alert(1)"):
            with self.assertRaises(Exception):
                _validate_https_url(bad)

    def test_find_duplicates_and_organize_dry_run_under_path_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "a.txt").write_bytes(b"identico-123")
            (root / "b.txt").write_bytes(b"identico-123")
            (root / "foto.png").write_bytes(b"img-bytes")
            expected_hash = hashlib.sha256(b"identico-123").hexdigest()

            pg = PathGuard(allowed_roots=[str(root)])
            ctx = ToolContext(actor="test", agent_id="personal_assistant", task_id="t", step_id="s", approval_id=None)

            dup_tool = FindDuplicatesTool(pg)
            dup_res = asyncio.run(dup_tool.execute({"path": str(root)}, ctx))
            self.assertTrue(dup_res.ok)
            self.assertEqual(dup_res.data["groups_count"], 1)
            self.assertEqual(dup_res.data["duplicate_groups"][0]["sha256"], expected_hash)

            org_tool = FileOrganizeTool(pg)
            preview = asyncio.run(org_tool.execute({"path": str(root), "dry_run": True}, ctx))
            self.assertTrue(preview.ok)
            self.assertEqual(preview.data["moved_count"], 0)
            self.assertEqual(preview.data["planned_count"], 3)
            self.assertTrue((root / "a.txt").is_file())

            with self.assertRaises(Exception):
                org_tool.validate_args({"path": "/etc"})

    def test_discord_draft_never_auto_sends_and_clipboard_risk_is_high(self) -> None:
        self.assertEqual(resolve_operation_spec("os.clipboard").risk_level, "high")
        self.assertEqual(resolve_operation_spec("os.input_control").risk_level, "high")
        self.assertEqual(resolve_operation_spec("os.ui_automation").risk_level, "high")
        self.assertEqual(resolve_operation_spec("fs.find_duplicates").risk_level, "low")
        self.assertEqual(resolve_operation_spec("fs.organize").risk_level, "medium")

        with tempfile.TemporaryDirectory() as tmpdir:
            pg = PathGuard(allowed_roots=[tmpdir])
            ks = KillSwitchController()
            tool = AppActionTool(pg, ks)
            with self.assertRaises(Exception):
                tool.validate_args({"app": "discord", "action": "send_message", "draft_text": "ciao"})
            ctx = ToolContext(actor="test", agent_id="personal_assistant", task_id="t", step_id="s", approval_id=None)
            with patch.object(sys, "platform", "linux"):
                res = asyncio.run(tool.execute({"app": "discord", "action": "draft_message", "draft_text": "ciao team"}, ctx))
                self.assertTrue(res.ok)
                self.assertTrue(res.data["draft_only"])
                self.assertFalse(res.data["auto_sent"])

    def test_clipboard_reports_unavailable_on_non_windows(self) -> None:
        tool = ClipboardTool()
        with patch.object(sys, "platform", "linux"):
            self.assertFalse(tool.availability().available)


if __name__ == "__main__":
    unittest.main()
