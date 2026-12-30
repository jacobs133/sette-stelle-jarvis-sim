"""Unit test per JARVIS v0.5.2 — Critical Autonomy Engine Repair.

Verifica in ambiente headless (Python 3.11 stdlib, senza Win32/Ollama/Playwright/FastAPI):
- Struct Win32 SendInput x64 (40 byte) / x86 (28 byte), UTF-8 PowerShell e rimozione BOM.
- Script UIA/DPI (GetForegroundWindow, SetProcessDpiAwarenessContext(-4), dpiScale reale, password guard, monitor reale).
- PermissionManager fail-closed, Kill Switch immediato su tool/browser/orchestratore e rilascio input.
- Registrazione browser.* (18 tool), taint web, unavailability onesta e allowlist research.
- Enforcement PathGuard su cartelle note Explorer e ApplicationAdapterRegistry (Discord draft_only).
- Verifica esiti reali su OpenAppTool, CloseAppTool, SpotifyController e verify_tool_result.
- Guardia di onestà post-generazione in ChatService (send_message e stream_message).
- ChatActionBridge outcome tracking completo e chaining su richieste multi-step.
- TaskOrchestrator: persistenza/acknowledgment live_instructions, sintesi onesta e stato 'cancelled'.
"""

from __future__ import annotations

import asyncio
import ctypes
import importlib.util
import inspect
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Stub leggeri per librerie opzionali assenti in container Linux minimali.
if "pydantic" not in sys.modules:
    _pyd = types.ModuleType("pydantic")

    class _BaseModel:
        def __init__(self, **kwargs):
            for k, v in kwargs.items():
                setattr(self, k, v)

    _pyd.BaseModel = _BaseModel  # type: ignore[attr-defined]
    _pyd.ConfigDict = dict  # type: ignore[attr-defined]
    _pyd.Field = lambda default=None, **_kw: default  # type: ignore[attr-defined]
    _pyd.field_validator = lambda *_a, **_kw: (lambda fn: fn)  # type: ignore[attr-defined]
    _pyd.model_validator = lambda *_a, **_kw: (lambda fn: fn)  # type: ignore[attr-defined]
    sys.modules["pydantic"] = _pyd

if "pydantic_settings" not in sys.modules:
    _ps = types.ModuleType("pydantic_settings")

    class _BaseSettings:
        def __init__(self, **kwargs):
            for k, v in kwargs.items():
                setattr(self, k, v)

    _ps.BaseSettings = _BaseSettings  # type: ignore[attr-defined]
    _ps.SettingsConfigDict = dict  # type: ignore[attr-defined]
    sys.modules["pydantic_settings"] = _ps

if "starlette" not in sys.modules:
    _st = types.ModuleType("starlette")
    _mw = types.ModuleType("starlette.middleware")
    _mwb = types.ModuleType("starlette.middleware.base")

    class _BaseHTTPMiddleware:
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

if "httpx" not in sys.modules:
    _httpx = types.ModuleType("httpx")
    _httpx.AsyncClient = object  # type: ignore[attr-defined]
    _httpx.HTTPError = Exception  # type: ignore[attr-defined]
    sys.modules["httpx"] = _httpx

if "fastapi" not in sys.modules:
    _fa = types.ModuleType("fastapi")
    _fa.status = SimpleNamespace(  # type: ignore[attr-defined]
        HTTP_400_BAD_REQUEST=400,
        HTTP_401_UNAUTHORIZED=401,
        HTTP_403_FORBIDDEN=403,
        HTTP_404_NOT_FOUND=404,
        HTTP_409_CONFLICT=409,
        HTTP_422_UNPROCESSABLE_ENTITY=422,
        HTTP_429_TOO_MANY_REQUESTS=429,
        HTTP_500_INTERNAL_SERVER_ERROR=500,
        HTTP_502_BAD_GATEWAY=502,
        HTTP_503_SERVICE_UNAVAILABLE=503,
        HTTP_504_GATEWAY_TIMEOUT=504,
    )
    sys.modules["fastapi"] = _fa

from app import __version__
from app.agents.orchestrator import TaskOrchestrator
from app.agents.specialists import build_specialist_registry
from app.config import Settings
from app.security.audit import AuditService
from app.security.path_guard import PathGuard
from app.security.permissions import (
    OPERATION_RISK_REGISTRY,
    PermissionManager,
    resolve_operation_spec,
)
from app.services.chat import ChatService
from app.services.chat_actions import ChatActionBridge, ChatActionContext
from app.services.universal_computer import (
    ExecutionOutcome,
    apply_honest_execution_guard,
    canonicalize_execution_status,
    verify_tool_result,
)
from app.tools.app_adapters import build_default_app_adapter_registry
from app.tools.base import ToolAdapter, ToolContext, ToolResult, ToolSpec
from app.tools.browser_tools import build_browser_tools
from app.tools.computer_autonomy import AppActionTool, _resolve_explorer_folder
from app.tools.computer_perception import capture_windows_uia_tree_sync
from app.tools.engine import ToolExecutionEngine
from app.tools.lifecycle import KillSwitchController
from app.tools.registry import ToolRegistry
from app.tools.spotify_control import SpotifyController
from app.tools.system_tools import CloseAppTool, OpenAppTool
from app.tools.ui_automation_tool import WindowsUiAutomationTool
from app.tools.win32_helpers import (
    build_win32_input_types,
    expected_win32_input_size,
    normalize_ps_json_list,
    normalize_ps_json_object,
    run_powershell_utf8,
    verify_foreground_window,
)
from app.web.browser_adapter import IsolatedBrowserAdapter


class _InMemoryOpsStore:
    """Stub minimale compatibile con OperationsStore per i test di engine/orchestratore."""

    def __init__(self) -> None:
        self.tasks: dict[str, dict] = {}
        self.steps: dict[str, dict] = {}
        self.messages: list[dict] = []
        self.audits: list[dict] = []
        self.invocations: list[dict] = []
        self.approvals: dict[str, dict] = {}

    def record_audit_event(self, **kwargs) -> dict:
        self.audits.append(dict(kwargs))
        return dict(kwargs)

    def create_approval(self, payload: dict) -> dict:
        aid = payload["id"]
        self.approvals[aid] = dict(payload)
        return dict(payload)

    def get_approval(self, approval_id: str) -> dict | None:
        return self.approvals.get(approval_id)

    def update_approval(self, approval_id: str, **kwargs) -> dict | None:
        if approval_id not in self.approvals:
            return None
        self.approvals[approval_id].update(kwargs)
        return dict(self.approvals[approval_id])

    def insert_tool_invocation(self, payload: dict) -> dict:
        self.invocations.append(dict(payload))
        return dict(payload)

    def update_tool_invocation(self, invocation_id: str, **kwargs) -> dict | None:
        for inv in self.invocations:
            if inv.get("id") == invocation_id:
                inv.update(kwargs)
                return dict(inv)
        return None

    def list_tool_invocations(self, *, task_id: str | None = None, limit: int = 100) -> list[dict]:
        rows = list(self.invocations)
        if task_id:
            rows = [r for r in rows if r.get("task_id") == task_id]
        return rows[-limit:]

    def create_task(self, payload: dict) -> dict:
        row = dict(payload)
        row.setdefault("checkpoint", {})
        self.tasks[row["id"]] = row
        return dict(row)

    def get_task(self, task_id: str) -> dict | None:
        row = self.tasks.get(task_id)
        return dict(row) if row is not None else None

    def list_tasks(self, *, status: str | None = None, limit: int = 100) -> list[dict]:
        rows = list(self.tasks.values())
        if status:
            rows = [r for r in rows if r.get("status") == status]
        return [dict(r) for r in rows[:limit]]

    def update_task(self, task_id: str, **kwargs) -> dict | None:
        if task_id not in self.tasks:
            return None
        self.tasks[task_id].update(kwargs)
        return dict(self.tasks[task_id])

    def insert_task_step(self, payload: dict) -> dict:
        row = dict(payload)
        row.setdefault("attempts", 0)
        row.setdefault("correction_cycle", 0)
        self.steps[row["id"]] = row
        return dict(row)

    def list_task_steps(self, task_id: str) -> list[dict]:
        rows = [dict(s) for s in self.steps.values() if s.get("task_id") == task_id]
        return sorted(rows, key=lambda s: int(s.get("seq") or 0))

    def update_task_step(self, step_id: str, **kwargs) -> dict | None:
        if step_id not in self.steps:
            return None
        self.steps[step_id].update(kwargs)
        return dict(self.steps[step_id])

    def insert_agent_message(self, payload: dict) -> dict:
        row = dict(payload)
        self.messages.append(row)
        return row

    def list_agent_messages(self, *, task_id: str | None = None, limit: int = 100) -> list[dict]:
        rows = list(self.messages)
        if task_id:
            rows = [m for m in rows if m.get("task_id") == task_id]
        return rows[-limit:]

    def list_agent_step_history(self, *, agent_id: str | None = None, limit: int = 80) -> list[dict]:
        return []


class _SlowInputTool(ToolAdapter):
    def __init__(self) -> None:
        self.released = False
        self.started = asyncio.Event()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="system.read",
            title="Slow Test Tool",
            description="Tool di test che attende a lungo.",
            category="system",
            read_only=True,
            default_timeout_s=10.0,
        )

    async def release_all_inputs(self) -> None:
        self.released = True

    async def execute(self, args, ctx: ToolContext) -> ToolResult:
        self.started.set()
        await asyncio.sleep(5.0)
        return ToolResult(ok=True, tool_name=self.spec.name, status="succeeded", summary="done")


class _StubToolEngine:
    def __init__(self, responses: dict[str, ToolResult]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict]] = []

    async def invoke(self, tool_name: str, args: dict, **kwargs) -> ToolResult:
        self.calls.append((tool_name, dict(args)))
        if tool_name in self.responses:
            return self.responses[tool_name]
        return ToolResult(ok=False, tool_name=tool_name, status="failed", summary="missing", error="missing")


class _FakeProvider:
    def __init__(self, reply_text: str) -> None:
        self.name = "fake"
        self.default_model = "fake-local"
        self.reply_text = reply_text

    async def generate(self, req):
        return SimpleNamespace(
            text=self.reply_text,
            provider=self.name,
            model=self.default_model,
            duration_ms=5,
        )

    async def stream(self, req):
        half = max(1, len(self.reply_text) // 2)
        yield self.reply_text[:half]
        yield self.reply_text[half:]


class _FakeMemory:
    def __init__(self) -> None:
        self.saved_assistant: list[str] = []

    async def record_user_message(self, **kwargs) -> None:
        return None

    async def retrieve_context(self, req):
        return SimpleNamespace(
            items=[],
            recent_conversation_snippets=[],
            is_recall_query=False,
            total_count=0,
            format_for_prompt=lambda: "",
        )

    async def record_turn(self, event) -> None:
        self.saved_assistant.append(event.assistant_content)

    async def record_assistant_message(self, **kwargs) -> None:
        self.saved_assistant.append(str(kwargs.get("content") or ""))


class TestV052AutonomyRepair(unittest.TestCase):
    def test_version_is_052(self) -> None:
        self.assertEqual(__version__, "0.5.2")

    def test_win32_input_struct_sizes_and_ps_helpers(self) -> None:
        self.assertEqual(expected_win32_input_size(8), 40)
        self.assertEqual(expected_win32_input_size(4), 28)
        _mouse_t, _keybd_t, _hw_t, _union_t, input_t = build_win32_input_types(ctypes)
        expected = expected_win32_input_size(ctypes.sizeof(ctypes.c_void_p))
        self.assertEqual(ctypes.sizeof(input_t), expected)

        # BOM + single object -> list
        self.assertEqual(normalize_ps_json_list('\ufeff{"Title":"Chrome"}'), [{"Title": "Chrome"}])
        self.assertEqual(normalize_ps_json_list('\ufeff[{"Title":"A"},{"Title":"B"}]'), [{"Title": "A"}, {"Title": "B"}])
        self.assertEqual(normalize_ps_json_list(""), [])
        self.assertEqual(normalize_ps_json_object('\ufeff{"ok":true}'), {"ok": True})
        self.assertEqual(normalize_ps_json_object("invalid"), {})

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = SimpleNamespace(returncode=0, stdout="ok", stderr="")
            run_powershell_utf8("powershell.exe", "Write-Output 'ciao'")
            args, kwargs = mock_run.call_args
            self.assertEqual(kwargs.get("encoding"), "utf-8")
            self.assertEqual(kwargs.get("errors"), "replace")
            self.assertFalse(kwargs.get("shell", False))
            self.assertIn("UTF8", args[0][-1])

        fake_user32 = SimpleNamespace(GetForegroundWindow=lambda: 123)
        self.assertTrue(verify_foreground_window(fake_user32, 123, attempts=1, delay_s=0.0))
        self.assertFalse(verify_foreground_window(fake_user32, 456, attempts=1, delay_s=0.0))

    def test_uia_and_perception_scripts_fix_root_dpi_and_password(self) -> None:
        # Verifica che computer_perception.py usi GetForegroundWindow + DPI awareness + dpiScale reale
        captured_scripts: list[str] = []

        def _fake_ps(ps_bin, script, env=None, timeout=10.0):
            captured_scripts.append(script)
            return SimpleNamespace(returncode=0, stdout='{"ok":true,"elements":[],"window_title":"Test","dpi_scale":1.5}', stderr="")

        with (
            patch("app.tools.computer_perception.sys.platform", "win32"),
            patch("app.tools.computer_perception.shutil.which", return_value="powershell.exe"),
            patch("app.tools.computer_perception.enable_dpi_awareness"),
            patch("app.tools.computer_perception.run_powershell_utf8", side_effect=_fake_ps),
        ):
            res = capture_windows_uia_tree_sync(title_filter="")
        self.assertTrue(res["ok"])
        self.assertEqual(len(captured_scripts), 1)
        self.assertIn("GetForegroundWindow", captured_scripts[0])
        self.assertIn("SetProcessDpiAwarenessContext", captured_scripts[0])
        self.assertIn("GetDpiForWindow", captured_scripts[0])

        uia_src = inspect.getsource(WindowsUiAutomationTool)
        self.assertIn("get_monitor_info_for_window", uia_src)
        self.assertIn("verify_foreground_window", uia_src)
        self.assertIn("IsPassword", uia_src)
        self.assertIn("IsOffscreen", uia_src)

    def test_tool_engine_fail_closed_on_permission_exception(self) -> None:
        async def _run():
            ops = _InMemoryOpsStore()
            audit = AuditService(ops_store=ops)
            ks = KillSwitchController(audit=audit)
            reg = ToolRegistry()
            tool = _SlowInputTool()
            reg.register(tool)

            class _BrokenPM:
                def evaluate(self, req):
                    raise RuntimeError("boom")

            engine = ToolExecutionEngine(
                registry=reg,
                permission_manager=_BrokenPM(),  # type: ignore[arg-type]
                kill_switch=ks,
                ops_store=ops,
                audit=audit,
            )
            res = await engine.invoke("system.read", {})
            self.assertFalse(res.ok)
            self.assertEqual(res.status, "denied")
            self.assertEqual(res.error_code, "permission_evaluation_error")
            self.assertEqual(res.risk_level, "high")
            self.assertTrue(any(a.get("event_type") == "permission.evaluation_failed" for a in ops.audits))

        asyncio.run(_run())

    def test_tool_engine_kill_switch_cancels_immediately_and_releases_inputs(self) -> None:
        async def _run():
            ops = _InMemoryOpsStore()
            audit = AuditService(ops_store=ops)
            ks = KillSwitchController(audit=audit)
            pg = PathGuard(allowed_roots=[tempfile.gettempdir()])
            pm = PermissionManager(ops_store=ops, audit=audit, path_guard=pg)
            reg = ToolRegistry()
            tool = _SlowInputTool()
            reg.register(tool)
            engine = ToolExecutionEngine(
                registry=reg,
                permission_manager=pm,
                kill_switch=ks,
                ops_store=ops,
                audit=audit,
            )

            invoke_task = asyncio.create_task(engine.invoke("system.read", {}))
            await asyncio.wait_for(tool.started.wait(), timeout=2.0)
            await ks.trigger(reason="test_stop")
            res = await asyncio.wait_for(invoke_task, timeout=2.0)
            self.assertFalse(res.ok)
            self.assertEqual(res.status, "kill_switch_active")
            self.assertTrue(res.cancelled)
            self.assertTrue(tool.released)

        asyncio.run(_run())

    def test_browser_kill_switch_hook_is_async_and_awaits_close(self) -> None:
        self.assertTrue(inspect.iscoroutinefunction(IsolatedBrowserAdapter._on_kill_switch))

        async def _run():
            ks = KillSwitchController()
            adapter = IsolatedBrowserAdapter(data_dir=None, kill_switch=ks)
            closed = False

            async def _fake_close():
                nonlocal closed
                await asyncio.sleep(0.01)
                closed = True
                return {"ok": True, "status": "closed"}

            adapter.close = _fake_close  # type: ignore[method-assign]
            await ks.trigger(reason="emergency")
            self.assertTrue(closed)

        asyncio.run(_run())

    def test_browser_tools_registered_tainted_and_risk_aligned(self) -> None:
        adapter = IsolatedBrowserAdapter(data_dir=None)
        tools = build_browser_tools(adapter)
        reg = ToolRegistry()
        for t in tools:
            reg.register(t)
        names = {t.spec.name for t in tools}
        self.assertEqual(len(names), 18)
        for name in names:
            self.assertIn(name, OPERATION_RISK_REGISTRY)
        self.assertEqual(resolve_operation_spec("browser.click").risk_level, "high")
        self.assertEqual(resolve_operation_spec("browser.fill").risk_level, "high")
        self.assertEqual(resolve_operation_spec("browser.download").risk_level, "high")
        self.assertEqual(resolve_operation_spec("browser.interact").risk_level, "high")
        self.assertIn("web", reg.get("browser.search").spec.produces_taint)
        self.assertIn("web", reg.get("browser.navigate").spec.produces_taint)
        self.assertFalse(reg.get("browser.open").availability().available)

        specialists = build_specialist_registry()
        research_tools = set(specialists["research"].allowed_tools)
        self.assertIn("browser.search", research_tools)
        self.assertIn("browser.page_state", research_tools)
        self.assertIn("browser.accessibility", research_tools)
        self.assertNotIn("browser.click", research_tools)
        self.assertNotIn("browser.fill", research_tools)
        self.assertNotIn("browser.download", research_tools)
        self.assertNotIn("browser.interact", research_tools)

    def test_explorer_folder_path_guard_and_app_adapter_enforcement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            allowed_dir = Path(tmp) / "allowed"
            allowed_dir.mkdir()
            pg = PathGuard(allowed_roots=[str(allowed_dir)])
            with patch("app.tools.computer_autonomy.resolve_known_folder", return_value=Path(tmp) / "blocked_downloads"):
                (Path(tmp) / "blocked_downloads").mkdir()
                with self.assertRaises(Exception):
                    _resolve_explorer_folder("download", pg)

        async def _run():
            adapters = build_default_app_adapter_registry()
            pg = PathGuard(allowed_roots=[tempfile.gettempdir()])
            ks = KillSwitchController()
            tool = AppActionTool(pg, ks, app_adapters=adapters)
            from app.tools.base import ToolExecutionError

            with self.assertRaises(ToolExecutionError) as cm1:
                tool.validate_args({"app": "spotify", "action": "non_existent"})
            self.assertEqual(cm1.exception.code, "invalid_action")
            with self.assertRaises(ToolExecutionError) as cm2:
                tool.validate_args({"app": "discord", "action": "send_message"})
            self.assertEqual(cm2.exception.code, "draft_only_blocked")

        asyncio.run(_run())

    def test_open_close_spotify_honest_statuses(self) -> None:
        async def _run():
            class _FakeLauncher:
                def launch(self, app_name: str, **_kwargs):
                    return {"ok": True, "verified": False, "app": {"name": app_name}, "error": "unverified"}

            ks = KillSwitchController()
            open_tool = OpenAppTool(ks, launcher=_FakeLauncher())
            open_res = await open_tool.execute({"app": "notepad"}, ToolContext())
            self.assertFalse(open_res.ok)
            self.assertEqual(open_res.status, "partially_completed")
            self.assertEqual(open_res.error_code, "launch_unverified")

            close_tool = CloseAppTool()
            with patch("app.tools.system_tools.sys.platform", "win32"), patch("subprocess.run") as mock_run:
                mock_run.return_value = SimpleNamespace(returncode=0, stdout="", stderr="")
                close_res = await close_tool.execute({"app": "nonexistent_app_xyz"}, ToolContext())
            self.assertFalse(close_res.ok)
            self.assertEqual(close_res.status, "failed")
            self.assertEqual(close_res.error_code, "process_not_found")

            sp = SpotifyController()
            with (
                patch("app.tools.spotify_control.sys.platform", "win32"),
                patch.object(sp, "_effective_token", return_value=""),
                patch("app.tools.spotify_control.os.startfile", create=True, return_value=None),
            ):
                sp_res = await sp.search_and_play("test track", auto_play=False)
            self.assertFalse(sp_res["ok"])
            self.assertFalse(sp_res["verified"])
            self.assertEqual(sp_res["status"], "partially_completed")

        asyncio.run(_run())

    def test_verify_tool_result_canonical_status_and_honesty_guard(self) -> None:
        self.assertEqual(canonicalize_execution_status("awaiting_approval"), "awaiting_permission")
        self.assertEqual(canonicalize_execution_status("kill_switch_active"), "cancelled")
        self.assertEqual(canonicalize_execution_status("draft_only"), "partially_completed")

        st, _, ver, _ = verify_tool_result("os.open_app", {"app": "Chrome"}, {"ok": True, "status": "succeeded", "data": {"verified": False}})
        self.assertEqual((st, ver), ("partially_completed", False))

        st, _, ver, _ = verify_tool_result("os.close_app", {"app": "Chrome"}, {"ok": True, "status": "succeeded", "data": {"closed_count": 0}})
        self.assertEqual((st, ver), ("failed", False))

        st, _, ver, _ = verify_tool_result("os.input_control", {"action": "type_text", "text": "ciao"}, {"ok": True, "status": "succeeded", "data": {"events_sent": 2}})
        self.assertEqual((st, ver), ("partially_completed", False))

        st, _, ver, _ = verify_tool_result("os.input_control", {"action": "type_text", "text": "ciao"}, {"ok": True, "status": "succeeded", "data": {"events_sent": 8, "verified": True}})
        self.assertEqual((st, ver), ("succeeded", True))

        st, _, ver, _ = verify_tool_result("os.app_action", {"app": "discord", "action": "draft_message"}, {"ok": True, "status": "succeeded", "data": {"draft_only": True}})
        self.assertEqual((st, ver), ("partially_completed", False))

        st, _, ver, _ = verify_tool_result("os.open_app", {"app": "Chrome"}, {"ok": False, "status": "kill_switch_active", "cancelled": True})
        self.assertEqual((st, ver), ("cancelled", False))

        ctx = ChatActionContext(
            outcomes=[
                ExecutionOutcome(
                    tool="os.open_app",
                    args={"app": "Spotify"},
                    status="failed",
                    verified=False,
                    evidence="app_not_found",
                )
            ]
        )
        guarded = apply_honest_execution_guard("Ho aperto Spotify per te!", ctx, user_message="Apri Spotify")
        self.assertIn("Nota di verifica", guarded)
        self.assertIn("os.open_app", guarded)

    def test_chat_actions_records_outcomes_and_chat_service_guards_replies(self) -> None:
        async def _run():
            fake_engine = _StubToolEngine(
                {
                    "system.read": ToolResult(ok=True, tool_name="system.read", status="succeeded", summary="CPU 12%", data={"cpu": 12}),
                    "os.list_windows": ToolResult(ok=True, tool_name="os.list_windows", status="succeeded", summary="2 finestre", data={"windows": []}),
                    "os.close_app": ToolResult(ok=False, tool_name="os.close_app", status="awaiting_approval", summary="Richiede GUI", approval_id="ap-1"),
                    "os.screen_read": ToolResult(ok=False, tool_name="os.screen_read", status="unavailable", summary="Solo Windows", error="windows_only"),
                }
            )
            bridge = ChatActionBridge(tool_engine=fake_engine)
            ctx1 = await bridge.run_for_message("Mostrami la RAM e le finestre aperte", conversation_id="conv-1")
            self.assertEqual({o.tool for o in ctx1.outcomes}, {"system.read", "os.list_windows"})

            ctx2 = await bridge.run_for_message("Chiudi Chrome", conversation_id="conv-2")
            self.assertEqual(len(ctx2.outcomes), 1)
            self.assertEqual(ctx2.outcomes[0].status, "awaiting_approval")

            ctx3 = await bridge.run_for_message("Cosa c'è sullo schermo?", conversation_id="conv-3")
            self.assertEqual(ctx3.outcomes[0].status, "unavailable")

            # ChatService send_message e stream_message applicano la guardia di onestà
            settings = Settings()
            provider = _FakeProvider("Ho chiuso Chrome immediatamente!")
            memory = _FakeMemory()
            svc = ChatService(provider=provider, settings=settings, memory_manager=memory, action_bridge=bridge)
            req = SimpleNamespace(
                message="Chiudi Chrome",
                conversation_id="conv-guard",
                history=[],
                model=None,
                temperature=0.0,
                num_ctx=None,
                project_id=None,
                input_mode="text",
            )
            resp = await svc.send_message(req)
            self.assertIn("Nota di verifica", resp.reply)
            self.assertIn("awaiting_approval", resp.reply)

            stream_obj = await svc.stream_message(req)
            chunks = [c async for c in stream_obj.stream]
            full_stream = "".join(chunks)
            self.assertIn("Nota di verifica", full_stream)
            self.assertIn("Nota di verifica", memory.saved_assistant[-1])

        asyncio.run(_run())

    def test_orchestrator_preserves_live_instructions_honest_synthesis_and_kill_switch_cancelled(self) -> None:
        async def _run():
            ops = _InMemoryOpsStore()
            audit = AuditService(ops_store=ops)
            ks = KillSwitchController(audit=audit)
            pg = PathGuard(allowed_roots=[tempfile.gettempdir()])
            pm = PermissionManager(ops_store=ops, audit=audit, path_guard=pg)
            reg = ToolRegistry()
            reg.register(_SlowInputTool())
            engine = ToolExecutionEngine(
                registry=reg,
                permission_manager=pm,
                kill_switch=ks,
                ops_store=ops,
                audit=audit,
            )
            orch = TaskOrchestrator(ops_store=ops, tool_engine=engine, kill_switch=ks, audit=audit)

            # 1) live_instructions preservate nel checkpoint e riconosciute durante step senza tool
            created = orch.create_task(
                title="Test live instructions",
                goal="Verifica checkpoint",
                steps=[
                    {"id": "s1", "seq": 1, "agent_id": "personal_assistant", "description": "Coordina fase 1"},
                    {"id": "s2", "seq": 2, "agent_id": "personal_assistant", "description": "Sintesi finale", "depends_on": ["s1"]},
                ],
            )
            tid = created["task"]["id"]
            orch.instruct_task(tid, "Dai priorità ai file PDF")
            result = await orch.execute_task(tid)
            cp = result["task"]["checkpoint"]
            self.assertIn("live_instructions", cp)
            self.assertEqual(cp["consumed_instruction_count"], 1)
            self.assertTrue(any(m.get("message_type") == "instruction_acknowledged" for m in ops.list_agent_messages(task_id=tid)))
            s2_summary = next(s["output_summary"] for s in result["steps"] if s["seq"] == 2)
            self.assertIn("Dai priorità ai file PDF", s2_summary)

            # 2) Kill Switch su task attivo -> stato task e step = cancelled
            created2 = orch.create_task(
                title="Test Kill Switch",
                goal="Arresto immediato",
                steps=[{"id": "k1", "seq": 1, "agent_id": "system", "description": "Slow read", "tool_name": "system.read", "args": {}}],
            )
            tid2 = created2["task"]["id"]
            exec_task = asyncio.create_task(orch.execute_task(tid2))
            await asyncio.sleep(0.05)
            await ks.trigger(reason="stop_now")
            res2 = await asyncio.wait_for(exec_task, timeout=2.0)
            self.assertEqual(res2["task"]["status"], "cancelled")
            self.assertEqual(res2["steps"][0]["status"], "cancelled")
            self.assertEqual(res2["steps"][0]["stage"], "kill_switch_active")

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
