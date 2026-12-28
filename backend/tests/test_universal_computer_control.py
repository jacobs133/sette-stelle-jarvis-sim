"""Test unitari per Universal Conversational Computer Control & Direct Execution (JARVIS v0.4.3)."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

# Consente di eseguire i test contro il PermissionManager reale anche in ambienti senza starlette/fastapi.
if "starlette" not in sys.modules:
    try:
        import starlette  # type: ignore[import-not-found]  # noqa: F401
    except ModuleNotFoundError:
        _st = types.ModuleType("starlette")
        _st_mw = types.ModuleType("starlette.middleware")
        _st_base = types.ModuleType("starlette.middleware.base")
        _st_resp = types.ModuleType("starlette.responses")
        _st_req = types.ModuleType("starlette.requests")
        _st_types = types.ModuleType("starlette.types")

        class _BaseHTTPMiddleware:
            def __init__(self, app=None, **kwargs):
                self.app = app

        class _JSONResponse:
            def __init__(self, content=None, status_code=200, headers=None):
                self.content = content
                self.status_code = status_code
                self.headers = headers or {}

        _st_base.BaseHTTPMiddleware = _BaseHTTPMiddleware
        _st_base.RequestResponseEndpoint = object
        _st_resp.JSONResponse = _JSONResponse
        _st_resp.Response = object
        _st_req.Request = object
        _st_types.ASGIApp = object
        sys.modules["starlette"] = _st
        sys.modules["starlette.middleware"] = _st_mw
        sys.modules["starlette.middleware.base"] = _st_base
        sys.modules["starlette.responses"] = _st_resp
        sys.modules["starlette.requests"] = _st_req
        sys.modules["starlette.types"] = _st_types

from app.events.bus import EventBus
from app.ops_store.repository import NoOpOperationsStore
from app.security.audit import AuditService
from app.security.path_guard import PathGuard
from app.security.permissions import (
    DIRECT_USER_CHAT_ALLOWLIST,
    PermissionManager,
    PermissionRequest,
)
from app.services.chat_actions import ChatActionBridge, _extract_close_app, _extract_search_query
from app.services.universal_computer import (
    UniversalComputerPlanner,
    extract_json_array,
    looks_like_computer_request,
    parse_browser_search,
    parse_clipboard_intent,
    parse_explorer_folder,
    parse_extension_search,
    parse_volume_percent,
    strip_window_qualifiers,
)
from app.tools.app_launcher import DiscoveredApp, WindowsAppLauncher, _SAFE_URI_RE, normalize_app_name
from app.tools.base import ToolExecutionError
from app.tools.computer_autonomy import AppActionTool, MediaControlTool
from app.tools.lifecycle import KillSwitchController


class _FakeToolResult:
    def __init__(
        self,
        *,
        ok: bool = True,
        status: str = "succeeded",
        summary: str = "ok",
        data: object = None,
        error: str | None = None,
        approval_id: str | None = None,
        tainted: bool = False,
        taint_sources: tuple[str, ...] = (),
    ) -> None:
        self.ok = ok
        self.status = status
        self.summary = summary
        self.data = data if data is not None else {}
        self.error = error
        self.approval_id = approval_id
        self.tainted = tainted
        self.taint_sources = taint_sources


class _FakeRegistry:
    def __init__(self, catalog: list[dict[str, object]]) -> None:
        self._catalog = catalog
        self._names = {str(item["name"]).lower() for item in catalog}

    def list_catalog(self) -> list[dict[str, object]]:
        return list(self._catalog)

    def get(self, name: str) -> object | None:
        return object() if name.strip().lower() in self._names else None


class _FakeToolEngine:
    def __init__(
        self,
        *,
        high_tools: tuple[str, ...] = ("os.close_app", "os.clipboard", "os.powershell", "os.ui_automation", "os.input_control"),
        registry: _FakeRegistry | None = None,
    ) -> None:
        self.calls: list[tuple[str, dict[str, object], str]] = []
        self._high_tools = set(high_tools)
        self.registry = registry

    async def invoke(self, name: str, args: dict[str, object], **kwargs: object) -> _FakeToolResult:
        actor = str(kwargs.get("actor") or "")
        self.calls.append((name, dict(args), actor))
        if name in self._high_tools:
            return _FakeToolResult(
                ok=False,
                status="awaiting_approval",
                summary="Richiesta approvazione GUI",
                approval_id=f"appr-{name}",
            )
        return _FakeToolResult(ok=True, status="succeeded", summary=f"eseguito {name}", data={"args": dict(args)})


class _FakeProvider:
    def __init__(self, reply_text: str) -> None:
        self.reply_text = reply_text
        self.calls = 0

    async def generate(self, _request: object) -> types.SimpleNamespace:
        self.calls += 1
        return types.SimpleNamespace(text=self.reply_text, provider="fake", model="fake-llm", duration_ms=5)


class _FakeEval:
    def __init__(self, allowed: bool, reason: str = "") -> None:
        self.allowed = allowed
        self.reason = reason


class _FakePM:
    def __init__(self, roots: list[str], allow_web: bool = False) -> None:
        self.path_guard = PathGuard(allowed_roots=roots)
        self._allow_web = allow_web

    def evaluate(self, _req: object) -> _FakeEval:
        return _FakeEval(self._allow_web, "" if self._allow_web else "Internet disabilitato")


class _FakeSearcher:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def search(self, query: str, limit: int = 6, language: str = "it") -> dict[str, object]:
        self.queries.append(query)
        return {
            "ok": True,
            "provider": "duckduckgo_https",
            "query": query,
            "results": [
                {
                    "title": "Ducati Panigale V4",
                    "url": "https://www.ducati.com/it/it/moto/panigale/panigale-v4",
                    "snippet": "Superbike Ducati Panigale V4.",
                }
            ],
        }


class _RecordingKillSwitch:
    def __init__(self, active: bool = False) -> None:
        self.is_active = active
        self.subprocesses: list[object] = []

    def register_subprocess(self, proc: object) -> None:
        self.subprocesses.append(proc)


class TestUniversalComputerControl(unittest.TestCase):
    def _build_permission_manager(self, tmpdir: str) -> tuple[PermissionManager, AuditService]:
        ops = NoOpOperationsStore()
        bus = EventBus()
        audit = AuditService(ops_store=ops, event_bus=bus)
        pg = PathGuard(allowed_roots=[tmpdir])
        pm = PermissionManager(ops_store=ops, audit=audit, path_guard=pg, event_bus=bus)
        return pm, audit

    def test_permission_manager_direct_user_chat_preserves_security(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pm, audit = self._build_permission_manager(tmp)

            recorded_outcomes: list[str] = []
            orig_record = audit.record

            def _spy_record(**kwargs: object) -> str:
                recorded_outcomes.append(str(kwargs.get("outcome") or ""))
                return orig_record(**kwargs)

            audit.record = _spy_record  # type: ignore[method-assign]

            # 1) Richiesta diretta umana untainted su app OS -> ALLOWED senza approvazione
            for op in ("os.open_app", "os.app_action", "os.media_control"):
                self.assertIn(op, DIRECT_USER_CHAT_ALLOWLIST)
                ev = pm.evaluate(
                    PermissionRequest(
                        operation=op,
                        target_summary="spotify",
                        actor="user_chat_direct",
                        agent_id="system",
                    )
                )
                self.assertTrue(ev.allowed, msg=f"{op} dovrebbe essere consentito direttamente per user_chat_direct")
                self.assertEqual(ev.decision, "allow")

            self.assertIn("allowed_direct_user_chat", recorded_outcomes)

            # 2) Agenti autonomi e actor generico restano gated da DEFAULT_POLICIES (ask)
            for non_direct_actor in ("agent", "jarvis", "chat"):
                ev = pm.evaluate(
                    PermissionRequest(
                        operation="os.open_app",
                        target_summary="spotify",
                        actor=non_direct_actor,
                        agent_id="system",
                    )
                )
                self.assertFalse(ev.allowed)
                self.assertEqual(ev.decision, "ask")

            # 3) Taint escalation blocca sempre l'esecuzione diretta
            ev_tainted = pm.evaluate(
                PermissionRequest(
                    operation="os.open_app",
                    target_summary="spotify",
                    actor="user_chat_direct",
                    agent_id="system",
                    tainted=True,
                    taint_sources=("web",),
                )
            )
            self.assertFalse(ev_tainted.allowed)
            self.assertEqual(ev_tainted.effective_risk, "high")
            self.assertTrue(ev_tainted.requires_ui_confirmation)

            # 4) TUTTE le operazioni HIGH richiedono sempre conferma GUI esplicita
            for high_op in (
                "os.close_app",
                "os.powershell",
                "os.ui_automation",
                "os.input_control",
                "os.clipboard",
                "fs.delete",
                "system.process_kill",
            ):
                ev_high = pm.evaluate(
                    PermissionRequest(
                        operation=high_op,
                        target_summary="target",
                        target_path=os.path.join(tmp, "x.txt") if high_op == "fs.delete" else None,
                        actor="user_chat_direct",
                        agent_id="system",
                    )
                )
                self.assertFalse(ev_high.allowed, msg=f"{high_op} non deve mai essere auto-eseguita")
                self.assertEqual(ev_high.effective_risk, "high")
                self.assertTrue(ev_high.requires_ui_confirmation)

            # 5) Policy esplicita 'deny' vince sempre su user_chat_direct
            pm.update_policy(scope="os", decision="deny", actor="user_ui")
            ev_denied = pm.evaluate(
                PermissionRequest(
                    operation="os.open_app",
                    target_summary="spotify",
                    actor="user_chat_direct",
                    agent_id="system",
                )
            )
            self.assertFalse(ev_denied.allowed)
            self.assertEqual(ev_denied.decision, "deny")

    def test_app_launcher_common_dirs_protocols_and_fallback(self) -> None:
        self.assertEqual(normalize_app_name("impostazioni dello schermo"), "settings_display")
        self.assertEqual(normalize_app_name("impostazioni del bluetooth"), "settings_bluetooth")
        self.assertTrue(_SAFE_URI_RE.match("spotify:"))
        self.assertTrue(_SAFE_URI_RE.match("discord:"))
        self.assertTrue(_SAFE_URI_RE.match("ms-settings:display"))
        self.assertTrue(_SAFE_URI_RE.match("ms-settings:bluetooth"))
        self.assertIsNone(_SAFE_URI_RE.match("powershell://evil"))

        with tempfile.TemporaryDirectory() as tmp:
            appdata = Path(tmp) / "AppData" / "Roaming"
            localappdata = Path(tmp) / "AppData" / "Local"
            spotify_exe = appdata / "Spotify" / "Spotify.exe"
            spotify_exe.parent.mkdir(parents=True)
            spotify_exe.write_bytes(b"mz")

            discord_old = localappdata / "Discord" / "app-1.0.9001" / "Discord.exe"
            discord_new = localappdata / "Discord" / "app-1.0.9012" / "Discord.exe"
            discord_old.parent.mkdir(parents=True)
            discord_new.parent.mkdir(parents=True)
            discord_old.write_bytes(b"mz")
            discord_new.write_bytes(b"mz")

            launcher = WindowsAppLauncher()
            env = {
                "APPDATA": str(appdata),
                "LOCALAPPDATA": str(localappdata),
                "PROGRAMFILES": str(Path(tmp) / "PF"),
                "PROGRAMFILES(X86)": str(Path(tmp) / "PF86"),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                found: list[DiscoveredApp] = []
                launcher._discover_windows_common_dirs(found.append)
                by_id = {a.id: a for a in found}
                self.assertIn("spotify", by_id)
                self.assertEqual(Path(by_id["spotify"].target), spotify_exe)
                self.assertIn("discord", by_id)
                self.assertEqual(Path(by_id["discord"].target), discord_new)

            # Fallback multi-strategia: primo candidato fallisce -> secondo candidato riesce
            broken = DiscoveredApp(id="spotify", name="Spotify", kind="exe", target=str(Path(tmp) / "missing.exe"), source="start_menu")
            healthy = DiscoveredApp(id="spotify", name="Spotify", kind="uri", target="spotify:", source="protocol")
            launcher._cache = [broken, healthy]
            launcher._cache_at = 9e12

            with mock.patch.object(launcher, "resolve_candidates", return_value=([broken, healthy], [])), \
                 mock.patch.object(launcher, "_try_launch_candidate", side_effect=[
                     {"ok": False, "error": "exe mancante", "error_code": "launch_failed"},
                     {"ok": True, "pid": 4242, "verified": True, "already_running": False},
                 ]), \
                 mock.patch.object(sys, "platform", "win32"):
                res = launcher.launch("Spotify")
                self.assertTrue(res["ok"])
                self.assertTrue(res["fallback_used"])
                self.assertEqual(res["method"], "protocol:uri")
                self.assertEqual(len(res["attempts"]), 2)
                self.assertFalse(res["attempts"][0]["ok"])
                self.assertTrue(res["attempts"][1]["ok"])

    def test_app_launcher_cache_miss_triggers_refresh(self) -> None:
        launcher = WindowsAppLauncher()
        calls: list[bool] = []
        spotify = DiscoveredApp(id="spotify", name="Spotify", kind="uri", target="spotify:", source="protocol")

        def fake_discover(*, force_refresh: bool = False) -> list[DiscoveredApp]:
            calls.append(force_refresh)
            return [spotify] if force_refresh else []

        with mock.patch.object(launcher, "discover_apps", side_effect=fake_discover):
            cands, _suggestions = launcher.resolve_candidates("Spotify")
            self.assertEqual(calls, [False, True])
            self.assertEqual(len(cands), 1)
            self.assertEqual(cands[0].id, "spotify")

    def test_media_and_app_action_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pg = PathGuard(allowed_roots=[tmp])
            ks = KillSwitchController()

            media = MediaControlTool()
            media.validate_args({"action": "set_volume", "level": 30})
            media.validate_args({"action": "set_volume", "level": 0})
            media.validate_args({"action": "set_volume", "level": 100})
            for bad in (True, -1, 101, "30", None):
                with self.assertRaises(ToolExecutionError):
                    media.validate_args({"action": "set_volume", "level": bad})

            app_action = AppActionTool(pg, ks)
            app_action.validate_args({"app": "explorer", "action": "open_folder", "path": "download"})
            app_action.validate_args({"app": "chrome", "action": "search", "query": "Ducati Panigale V4"})
            with self.assertRaises(ToolExecutionError):
                app_action.validate_args({"app": "chrome", "action": "open_url", "url": "http://example.com"})
            with self.assertRaises(ToolExecutionError):
                app_action.validate_args({"app": "chrome", "action": "open_url", "url": "https://127.0.0.1/admin"})
            with self.assertRaises(ToolExecutionError):
                app_action.validate_args({"app": "explorer", "action": "open_folder", "path": "/etc/passwd"})

    def test_parsers_cover_user_examples(self) -> None:
        self.assertEqual(parse_volume_percent("Abbassa il volume al 30%."), 30)
        self.assertEqual(parse_volume_percent("Imposta il volume a 80"), 80)
        self.assertIsNone(parse_volume_percent("Abbassa il volume"))
        self.assertIsNone(parse_volume_percent("Imposta il volume al 150%"))

        self.assertEqual(parse_explorer_folder("Apri la cartella Download."), "download")
        self.assertEqual(parse_explorer_folder("Apri il desktop"), "desktop")
        self.assertIsNone(parse_explorer_folder("Apri il progetto JARVIS"))

        self.assertEqual(parse_extension_search("Trova tutti i PDF sul desktop."), ("desktop", ".pdf"))
        self.assertEqual(parse_extension_search("Cerca i file docx in documenti"), ("documenti", ".docx"))

        self.assertEqual(
            parse_browser_search("Apri Chrome e cerca informazioni sulla Ducati Panigale V4."),
            ("chrome", "Ducati Panigale V4"),
        )
        self.assertEqual(
            _extract_search_query("Apri Chrome e cerca informazioni sulla Ducati Panigale V4."),
            "Ducati Panigale V4",
        )
        self.assertEqual(strip_window_qualifiers("tutte le finestre di Chrome"), "Chrome")
        self.assertEqual(_extract_close_app("Chiudi tutte le finestre di Chrome."), "Chrome")
        self.assertEqual(parse_clipboard_intent("Leggi gli appunti"), {"action": "read"})
        self.assertEqual(parse_clipboard_intent("Copia negli appunti: ciao mondo"), {"action": "write", "text": "ciao mondo"})
        self.assertFalse(looks_like_computer_request("Ciao, come stai oggi?"))
        self.assertTrue(looks_like_computer_request("Controlla lo spazio su disco del PC"))
        self.assertEqual(
            extract_json_array('```json\n[{"tool": "system.read", "args": {}}]\n```'),
            [{"tool": "system.read", "args": {}}],
        )

    def test_chat_action_bridge_executes_all_examples_and_keeps_high_gated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine = _FakeToolEngine()
            searcher = _FakeSearcher()
            pm = _FakePM([tmp], allow_web=True)
            bridge = ChatActionBridge(
                tool_engine=engine,
                permission_manager=pm,
                web_search_provider=searcher,
            )

            async def _run() -> None:
                # 1) "Jarvis, apri Spotify."
                ctx = await bridge.run_for_message("Jarvis, apri Spotify.", conversation_id="conv-u1")
                self.assertIn("os.open_app", ctx.executed_tools)
                self.assertEqual(engine.calls[-1], ("os.open_app", {"app": "Spotify"}, "user_chat_direct"))

                # 2) "Apri Chrome e cerca informazioni sulla Ducati Panigale V4."
                engine.calls.clear()
                ctx = await bridge.run_for_message(
                    "Apri Chrome e cerca informazioni sulla Ducati Panigale V4.",
                    conversation_id="conv-u2",
                )
                self.assertEqual(
                    engine.calls,
                    [("os.app_action", {"app": "chrome", "action": "search", "query": "Ducati Panigale V4"}, "user_chat_direct")],
                )
                self.assertIn("web.search", ctx.executed_tools)
                self.assertEqual(searcher.queries[-1], "Ducati Panigale V4")
                self.assertTrue(ctx.tainted)

                # 3) "Abbassa il volume al 30%."
                engine.calls.clear()
                ctx = await bridge.run_for_message("Abbassa il volume al 30%.", conversation_id="conv-u3")
                self.assertEqual(
                    engine.calls,
                    [("os.media_control", {"action": "set_volume", "level": 30}, "user_chat_direct")],
                )

                # 4) "Apri Discord."
                engine.calls.clear()
                await bridge.run_for_message("Apri Discord.", conversation_id="conv-u4")
                self.assertEqual(engine.calls, [("os.open_app", {"app": "Discord"}, "user_chat_direct")])

                # 5) "Apri la cartella Download."
                engine.calls.clear()
                await bridge.run_for_message("Apri la cartella Download.", conversation_id="conv-u5")
                self.assertEqual(
                    engine.calls,
                    [("os.app_action", {"app": "explorer", "action": "open_folder", "path": "download"}, "user_chat_direct")],
                )

                # 6) "Trova tutti i PDF sul desktop." (Desktop non autorizzato in PathGuard -> avviso onesto)
                engine.calls.clear()
                ctx = await bridge.run_for_message("Trova tutti i PDF sul desktop.", conversation_id="conv-u6")
                self.assertEqual(engine.calls, [])
                self.assertTrue(any("PathGuard" in b for b in ctx.blocks))

                # 7) "Apri le impostazioni dello schermo."
                engine.calls.clear()
                await bridge.run_for_message("Apri le impostazioni dello schermo.", conversation_id="conv-u7")
                self.assertEqual(
                    engine.calls,
                    [("os.open_app", {"app": "impostazioni dello schermo"}, "user_chat_direct")],
                )

                # 8) "Chiudi tutte le finestre di Chrome." -> HIGH awaiting_approval
                engine.calls.clear()
                ctx = await bridge.run_for_message("Chiudi tutte le finestre di Chrome.", conversation_id="conv-u8")
                self.assertEqual(engine.calls[-1][0], "os.close_app")
                self.assertEqual(engine.calls[-1][1], {"app": "Chrome"})
                self.assertTrue(any("HIGH" in b and "appr-os.close_app" in b for b in ctx.blocks))

                # 9) "Leggi gli appunti" -> HIGH awaiting_approval
                engine.calls.clear()
                ctx = await bridge.run_for_message("Leggi gli appunti", conversation_id="conv-u9")
                self.assertEqual(engine.calls, [("os.clipboard", {"action": "read"}, "user_chat_direct")])
                self.assertTrue(any("HIGH" in b and "appr-os.clipboard" in b for b in ctx.blocks))

                # 10) OCR screenshot
                engine.calls.clear()
                await bridge.run_for_message("Fai uno screenshot e leggi il testo", conversation_id="conv-u10")
                self.assertEqual(engine.calls, [("os.screen_read", {"include_ocr": True}, "user_chat_direct")])

            asyncio.run(_run())

    def test_dynamic_action_discovery_validates_tools_and_skips_chat(self) -> None:
        registry = _FakeRegistry(
            [
                {"name": "system.read", "description": "Stato sistema", "risk_level": "low", "parameters_schema": {"properties": {}}},
                {"name": "os.powershell", "description": "PowerShell", "risk_level": "high", "parameters_schema": {"properties": {"script": {"type": "string"}}}},
            ]
        )
        engine = _FakeToolEngine(registry=registry)
        fake_llm = _FakeProvider(
            '```json\n'
            '[{"tool": "tool.inventato", "args": {}},'
            ' {"tool": "os.powershell", "args": {"script": "Get-Volume"}, "reason": "Leggi spazio disco"}]\n'
            '```'
        )
        bridge = ChatActionBridge(
            tool_engine=engine,
            permission_manager=_FakePM([]),
            tool_registry=registry,
            model_provider=fake_llm,
            planner=UniversalComputerPlanner(),
        )

        async def _run() -> None:
            # Conversazione pura: non interroga il planner
            ctx_chat = await bridge.run_for_message("Ciao, raccontami una storia", conversation_id="conv-c1")
            self.assertEqual(fake_llm.calls, 0)
            self.assertEqual(ctx_chat.executed_tools, [])

            # Richiesta PC non coperta da regex: scopre tool reale, scarta tool inventato, mantiene HIGH approval!
            ctx_pc = await bridge.run_for_message(
                "Controlla lo spazio libero sul disco C del computer",
                conversation_id="conv-c2",
            )
            self.assertEqual(fake_llm.calls, 1)
            self.assertEqual(ctx_pc.executed_tools, ["os.powershell"])
            self.assertTrue(any("appr-os.powershell" in b for b in ctx_pc.blocks))

        asyncio.run(_run())

    def test_kill_switch_blocks_new_universal_intents(self) -> None:
        engine = _FakeToolEngine()
        ks = _RecordingKillSwitch(active=True)
        bridge = ChatActionBridge(tool_engine=engine, permission_manager=_FakePM([]), kill_switch=ks)

        ctx = asyncio.run(bridge.run_for_message("Abbassa il volume al 30%", conversation_id="conv-ks"))
        self.assertEqual(engine.calls, [])
        self.assertTrue(any("Kill Switch" in b for b in ctx.blocks))


if __name__ == "__main__":
    unittest.main()
