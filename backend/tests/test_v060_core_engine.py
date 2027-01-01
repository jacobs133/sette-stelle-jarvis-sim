"""Suite di test strutturali e funzionali per JARVIS v0.6.0 (Core Engine Rebuild).

Copre:
1. ToolRegistry dinamico su 52 tool e 12 domini (zero troncamento alfabetico + discovery).
2. Schemi nativi Ollama + meta-tool ``tools.discover`` + validazione ``required``.
3. Accumulo frammenti streaming NDJSON ``tool_calls`` (quando ``httpx`` è disponibile).
4. Verifica ``run_native_or_json_tool_step`` senza ``UniversalComputerReasoner`` e con ``model_name``.
5. Verifica onesta ``os.screen_read`` (``unavailable`` / ``partially_completed`` / ``succeeded``).
6. Coerenza ``normalize_bounds_payload`` e ``ComputerPerceptionEngine.resolve_async``.
7. Routing prima del planning, loop nativo multi-turn, Kill Switch, approvazioni e ``images``
   multimodali (eseguiti live se le dipendenze runtime sono installate, altrimenti verificati
   contrattualmente con skip esplicito per i test HTTP/Pydantic).
8. ``TaskOrchestrator`` lifecycle live e lettura attiva di ``ExperienceStore``.
9. Coerenza versione ``0.6.0`` su config, backend, frontend, packaging spec, CI e launcher.
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


HAS_PYDANTIC = _has_module("pydantic")
HAS_HTTPX = _has_module("httpx")
HAS_FASTAPI = _has_module("fastapi")
HAS_STARLETTE = _has_module("starlette")


def _make_dummy_adapter(
    name: str,
    *,
    category: str = "os",
    description: str = "",
    parameters_schema: dict[str, Any] | None = None,
    available: bool = True,
) -> Any:
    from app.tools.base import ToolAdapter, ToolAvailability, ToolSpec

    spec = ToolSpec(
        name=name,
        title=name,
        description=description or f"Tool {name}",
        category=category,
        read_only=True,
        idempotent=True,
        parameters_schema=parameters_schema or {"type": "object", "properties": {"query": {"type": "string"}}},
    )

    class _Dummy(ToolAdapter):
        @property
        def spec(self) -> ToolSpec:
            return spec

        def availability(self) -> ToolAvailability:
            return ToolAvailability(available=available, reason="" if available else "unavailable")

        async def execute(self, arguments: dict[str, Any], ctx: Any) -> Any:
            return {"ok": True, "arguments": arguments}

    return _Dummy()


def _build_52_tool_registry() -> Any:
    from app.tools.registry import ToolRegistry

    specs = [
        # filesystem (5)
        ("fs.list_dir", "filesystem", "Elenca file e cartelle"),
        ("fs.read_file", "filesystem", "Leggi contenuto file di testo"),
        ("fs.write_file", "filesystem", "Scrivi contenuto su file"),
        ("fs.search_files", "filesystem", "Cerca file per nome o contenuto"),
        ("fs.file_info", "filesystem", "Metadati e dimensioni file"),
        # browser (5)
        ("browser.open_url", "browser", "Apri URL nel browser"),
        ("browser.navigate", "browser", "Naviga alla pagina indicata"),
        ("browser.click", "browser", "Clicca elemento DOM nel browser"),
        ("browser.type", "browser", "Scrivi in un campo del browser"),
        ("browser.read_page", "browser", "Leggi testo pagina web corrente"),
        # web_search (3)
        ("web.search", "web", "Ricerca web su DuckDuckGo"),
        ("web.fetch_url", "web", "Scarica contenuto testuale pagina HTTPS"),
        ("web.news", "web", "Cerca notizie recenti online"),
        # desktop_apps (4)
        ("os.open_app", "os", "Apri applicazione Windows installata"),
        ("os.close_app", "os", "Chiudi applicazione attiva"),
        ("os.list_apps", "os", "Elenca applicazioni rilevate"),
        ("media.play", "media", "Avvia riproduzione musicale o media"),
        # window_management (5)
        ("os.list_windows", "os", "Elenca finestre aperte"),
        ("os.focus_window", "os", "Porta finestra in primo piano"),
        ("os.minimize_window", "os", "Riduci finestra a icona"),
        ("os.maximize_window", "os", "Massimizza finestra"),
        ("os.active_window", "os", "Leggi titolo finestra attiva"),
        # ui_automation (5)
        ("uia.find_element", "uia", "Trova controllo UI Automation"),
        ("uia.click_element", "uia", "Clicca controllo UI Automation"),
        ("uia.type_text", "uia", "Scrivi in controllo UI Automation"),
        ("uia.list_tree", "uia", "Leggi albero controlli finestra"),
        ("uia.invoke", "uia", "Invoca azione su pulsante UI"),
        # computer_perception (4)
        ("os.screen_read", "os", "Leggi schermo con OCR e Vision"),
        ("os.screenshot", "os", "Acquisisci screenshot locale"),
        ("os.ocr_region", "os", "Estrai testo OCR da regione"),
        ("vision.locate", "vision", "Localizza elemento visivo nello schermo"),
        # input_control (4)
        ("input.click", "input", "Click mouse a coordinate reali"),
        ("input.type", "input", "Digita testo da tastiera"),
        ("input.hotkey", "input", "Invia combinazione tasti"),
        ("input.scroll", "input", "Scorri pagina o finestra"),
        # powershell_os (5)
        ("os.system_info", "os", "Leggi informazioni di sistema"),
        ("os.clipboard_read", "os", "Leggi appunti di sistema"),
        ("os.clipboard_write", "os", "Scrivi appunti di sistema"),
        ("os.run_shell", "shell", "Esegui comando locale sicuro"),
        ("os.processes", "os", "Elenca processi attivi"),
        # memory (4)
        ("memory.search", "memory", "Cerca ricordi persistenti"),
        ("memory.save", "memory", "Salva un nuovo ricordo"),
        ("memory.update", "memory", "Aggiorna ricordo esistente"),
        ("memory.delete", "memory", "Elimina ricordo salvato"),
        # tasks_automation (4)
        ("dev.run_tests", "dev", "Esegui suite di test"),
        ("dev.git_status", "dev", "Verifica stato repository"),
        ("tasks.create", "tasks", "Crea task persistente"),
        ("tasks.list", "tasks", "Elenca task persistenti"),
        # voice_audio (4)
        ("voice.speak", "voice", "Sintetizza testo con TTS locale"),
        ("voice.status", "voice", "Leggi stato motore vocale"),
        ("audio.set_volume", "audio", "Imposta volume sistema"),
        ("audio.mute", "audio", "Silenzia o riattiva audio"),
    ]
    assert len(specs) == 52
    registry = ToolRegistry()
    for name, category, desc in specs:
        registry.register(_make_dummy_adapter(name, category=category, description=desc))
    return registry


@unittest.skipUnless(HAS_STARLETTE, "starlette non installato in questo ambiente Python (importato transitivamente da app.security.auth)")
class TestToolRegistryV060(unittest.TestCase):
    def test_zero_truncation_across_all_52_tools_and_12_domains(self) -> None:
        from app.tools.registry import TOOL_DOMAINS

        registry = _build_52_tool_registry()
        all_tools = registry.select_tools_for_goal("aiutami a fare una cosa", max_tools=None)
        self.assertEqual(len(all_tools), 52)
        domains = registry.list_domains()
        self.assertGreaterEqual(len(domains), 10)
        for domain_name in domains:
            self.assertIn(domain_name, TOOL_DOMAINS)

    def test_dynamic_selection_prioritizes_goal_domains_not_alphabet(self) -> None:
        registry = _build_52_tool_registry()
        selected = registry.select_tools_for_goal(
            "Apri Chrome e cerca il meteo di domani",
            max_tools=16,
        )
        names = {item["name"] for item in selected}
        self.assertLessEqual(len(names), 16)
        # Nonostante "z"/"w"/"u" vengano dopo alfabeticamente, i tool rilevanti devono comparire.
        self.assertIn("os.open_app", names)
        self.assertTrue(any(n.startswith("web.") for n in names))
        self.assertTrue(any(n.startswith("browser.") for n in names))

    def test_discover_tools_finds_offloaded_domain(self) -> None:
        registry = _build_52_tool_registry()
        found = registry.discover_tools("ricordo memoria", limit=8)
        names = {item["name"] for item in found}
        self.assertIn("memory.search", names)
        self.assertIn("memory.save", names)

    def test_build_ollama_tool_schemas_filters_required_and_adds_discover(self) -> None:
        from app.services.universal_computer import DISCOVER_TOOLS_SCHEMA, build_ollama_tool_schemas

        registry = _build_52_tool_registry()
        registry.register(
            _make_dummy_adapter(
                "custom.bad_required",
                category="os",
                parameters_schema={
                    "type": "object",
                    "properties": {"valid_arg": {"type": "string"}},
                    "required": ["valid_arg", "ghost_arg"],
                },
            )
        )
        schemas = build_ollama_tool_schemas(
            registry,
            goal_text="custom bad_required",
            max_tools=None,
            include_discover_tool=True,
        )
        names = [s["function"]["name"] for s in schemas]
        self.assertIn(DISCOVER_TOOLS_SCHEMA["function"]["name"], names)
        custom = next(s for s in schemas if s["function"]["name"] == "custom.bad_required")
        self.assertEqual(custom["function"]["parameters"]["required"], ["valid_arg"])


class TestPerceptionAndVerificationV060(unittest.TestCase):
    @unittest.skipUnless(HAS_STARLETTE, "starlette non installato in questo ambiente Python (importato transitivamente da app.security.auth)")
    def test_normalize_bounds_payload_supports_bounds_and_xy(self) -> None:
        from app.tools.computer_perception import normalize_bounds_payload

        b1 = normalize_bounds_payload({"bounds": {"left": 10, "top": 20, "right": 110, "bottom": 70}})
        self.assertEqual(b1, {"left": 10, "top": 20, "right": 110, "bottom": 70, "width": 100, "height": 50})

        b2 = normalize_bounds_payload({"bounds": {"left": 5, "top": 15, "width": 60, "height": 40}})
        self.assertEqual(b2, {"left": 5, "top": 15, "right": 65, "bottom": 55, "width": 60, "height": 40})

        b3 = normalize_bounds_payload({"x": 200, "y": 100}, default_w=48, default_h=32)
        self.assertEqual(b3, {"left": 176, "top": 84, "right": 224, "bottom": 116, "width": 48, "height": 32})

        self.assertIsNone(normalize_bounds_payload(None))
        self.assertIsNone(normalize_bounds_payload({}))

    @unittest.skipUnless(HAS_STARLETTE, "starlette non installato in questo ambiente Python (importato transitivamente da app.security.auth)")
    def test_resolve_async_invokes_async_vision_localizer(self) -> None:
        from app.tools.computer_perception import ComputerPerceptionEngine, PerceptionSnapshot, UIElement

        engine = ComputerPerceptionEngine()

        async def _fake_async_vision(snap_obj: Any, query: str) -> dict[str, Any]:
            self.assertEqual(snap_obj.window_title, "Test")
            self.assertIn("pulsante", query.lower())
            return {"found": True, "x": 320, "y": 180, "confidence": 0.91, "label": "Pulsante Cerca"}

        engine.set_async_vision_localizer(_fake_async_vision)
        self.assertTrue(engine.status()["async_vision_localizer_configured"])

        snap = PerceptionSnapshot(
            snapshot_id="snap-1",
            captured_at="2026-01-01T00:00:00+00:00",
            window_title="Test",
            process_name="chrome.exe",
            window_hwnd=1,
            elements=[
                UIElement(
                    element_id="e1",
                    name="Altro",
                    control_type="button",
                    bounds={"left": 0, "top": 0, "right": 10, "bottom": 10},
                ),
            ],
        )
        engine._history.append(snap)
        res = asyncio.run(engine.resolve_async("pulsante cerca"))
        self.assertTrue(res.get("found"))
        self.assertEqual(res.get("strategy"), "vision_localization")
        self.assertEqual(res.get("preferred_method"), "vision_coords")
        el = res.get("element") or {}
        bounds = el.get("bounds") or {}
        self.assertIn("left", bounds)
        self.assertIn("right", bounds)

    def test_verify_tool_result_screen_read_honest_states(self) -> None:
        from app.services.universal_computer import verify_tool_result

        status_u, _stage_u, verified_u, _ev_u = verify_tool_result(
            "os.screen_read",
            {"include_ocr": True, "describe_query": "cosa vedi?"},
            {
                "ok": False,
                "status": "unavailable",
                "error": "OCR e Vision non disponibili.",
                "data": {
                    "ocr_available": False,
                    "vision_available": False,
                    "active_window": {"title": ""},
                },
            },
        )
        self.assertFalse(verified_u)
        self.assertEqual(status_u, "unavailable")

        status_p, _stage_p, verified_p, _ev_p = verify_tool_result(
            "os.screen_read",
            {"include_ocr": True, "describe_query": "cosa vedi?"},
            {
                "ok": True,
                "status": "ok",
                "data": {
                    "ocr_available": True,
                    "ocr_engine": "tesseract",
                    "vision_available": False,
                    "active_window": {"title": "Chrome"},
                },
            },
        )
        self.assertFalse(verified_p)
        self.assertEqual(status_p, "partially_completed")

        status_ok, stage_ok, verified_ok, ev_ok = verify_tool_result(
            "os.screen_read",
            {"include_ocr": True, "describe_query": "cosa vedi?"},
            {
                "ok": True,
                "status": "ok",
                "data": {
                    "ocr_available": True,
                    "ocr_engine": "tesseract",
                    "vision_available": True,
                    "vision_model": "llava:latest",
                    "active_window": {"title": "Chrome"},
                },
            },
        )
        self.assertTrue(verified_ok)
        self.assertEqual(status_ok, "succeeded")
        self.assertEqual(stage_ok, "task_verified")
        self.assertIn("OCR", ev_ok)
        self.assertIn("Vision", ev_ok)


class TestPlannerAndStreamHelpersV060(unittest.TestCase):
    def test_no_universal_computer_reasoner_nameerror_remains(self) -> None:
        for path in (BACKEND_DIR / "app").rglob("*.py"):
            content = path.read_text(encoding="utf-8")
            self.assertNotIn(
                "UniversalComputerReasoner",
                content,
                f"Riferimento obsoleto UniversalComputerReasoner trovato in {path}",
            )

    @unittest.skipUnless(HAS_STARLETTE, "starlette non installato in questo ambiente Python (importato transitivamente da app.security.auth)")
    def test_run_native_or_json_tool_step_passes_model_and_uses_planner(self) -> None:
        from app.services.universal_computer import run_native_or_json_tool_step

        registry = _build_52_tool_registry()
        seen_models: list[str | None] = []

        class _FakeProvider:
            default_model = "default-model"

            async def show_model(self, name: str) -> Any:
                return SimpleNamespace(supports_tools=True)

            async def generate(self, req: Any) -> Any:
                seen_models.append(req.model)
                return SimpleNamespace(
                    text="",
                    tool_calls=(
                        SimpleNamespace(name="web.search", arguments={"query": "meteo domani"}),
                    ),
                )

        actions, mode = asyncio.run(
            run_native_or_json_tool_step(
                goal_text="cerca il meteo di domani",
                registry=registry,
                provider=_FakeProvider(),
                model_name="qwen2.5:14b",
            )
        )
        self.assertEqual(mode, "native_tool_calls")
        self.assertEqual(seen_models, ["qwen2.5:14b"])
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].tool, "web.search")

    @unittest.skipUnless(HAS_STARLETTE, "starlette non installato in questo ambiente Python (importato transitivamente da app.security.auth)")
    def test_complex_natural_request_detection(self) -> None:
        from app.services.chat_actions import ChatActionBridge

        self.assertTrue(
            ChatActionBridge._is_complex_natural_request(
                "Apri Chrome, cerca il meteo di domani e confronta le temperature"
            )
        )
        self.assertFalse(ChatActionBridge._is_complex_natural_request("che ore sono"))

    @unittest.skipUnless(HAS_HTTPX, "httpx non installato in questo ambiente Python")
    def test_ollama_stream_tool_calls_accumulation(self) -> None:
        from app.providers.ollama import OllamaProvider

        acc: list[dict[str, Any]] = []
        OllamaProvider._accumulate_stream_tool_calls(
            acc,
            [{"index": 0, "id": "call_1", "function": {"name": "web.search", "arguments": '{"que'}}],
        )
        OllamaProvider._accumulate_stream_tool_calls(
            acc,
            [{"index": 0, "function": {"arguments": 'ry": "meteo domani"}'}}],
        )
        calls = OllamaProvider._finalize_stream_tool_calls(acc)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].name, "web.search")
        self.assertEqual(calls[0].arguments, {"query": "meteo domani"})
        self.assertEqual(calls[0].call_id, "call_1")

    @unittest.skipUnless(HAS_HTTPX, "httpx non installato in questo ambiente Python")
    def test_ollama_stream_events_reassembles_fragmented_ndjson_tool_calls(self) -> None:
        import httpx

        from app.providers.base import GenerationRequest, ProviderMessage
        from app.providers.ollama import OllamaProvider

        ndjson_lines = [
            json.dumps({"model": "qwen2.5:14b", "message": {"role": "assistant", "content": "", "tool_calls": [{"index": 0, "id": "tc_1", "function": {"name": "web.search", "arguments": '{"que'}}]}, "done": False}),
            json.dumps({"model": "qwen2.5:14b", "message": {"role": "assistant", "content": "", "tool_calls": [{"index": 0, "function": {"arguments": 'ry":"meteo domani"}'}}]}, "done": False}),
            json.dumps({"model": "qwen2.5:14b", "message": {"role": "assistant", "content": ""}, "done": True}),
        ]

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                content="\n".join(ndjson_lines).encode("utf-8"),
                headers={"content-type": "application/x-ndjson"},
            )

        transport = httpx.MockTransport(_handler)
        provider = OllamaProvider(
            base_url="http://127.0.0.1:11434",
            default_model="qwen2.5:14b",
            transport=transport,
        )

        async def _run() -> list[Any]:
            req = GenerationRequest(messages=[ProviderMessage(role="user", content="meteo domani")])
            return [ev async for ev in provider.stream_events(req)]

        events = asyncio.run(_run())
        tc_events = [e for e in events if e.kind == "tool_calls"]
        done_events = [e for e in events if e.kind == "done"]
        self.assertEqual(len(tc_events), 1)
        self.assertEqual(len(done_events), 1)
        self.assertEqual(tc_events[0].tool_calls[0].name, "web.search")
        self.assertEqual(tc_events[0].tool_calls[0].arguments, {"query": "meteo domani"})


class TestOrchestratorAndChatContractsV060(unittest.TestCase):
    @unittest.skipUnless(HAS_STARLETTE, "starlette non installato in questo ambiente Python (importato transitivamente da app.security.auth)")
    def test_orchestrator_live_lifecycle_and_experience_guidance(self) -> None:
        from app.agents.orchestrator import TaskOrchestrator
        from app.memory.experience_store import ExperienceStore
        from app.ops_store.repository import OperationsStore
        from app.security.audit import AuditService
        from app.security.path_guard import PathGuard
        from app.security.permissions import PermissionManager
        from app.tools.engine import ToolExecutionEngine
        from app.tools.lifecycle import KillSwitchController

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ops = OperationsStore(data_dir=tmp_path)
            exp = ExperienceStore(db_path=tmp_path / "experience.db")
            try:
                audit = AuditService(ops_store=ops)
                ks = KillSwitchController(audit=audit)
                perm = PermissionManager(
                    ops_store=ops,
                    audit=audit,
                    path_guard=PathGuard(allowed_roots=[str(tmp_path)]),
                )
                registry = _build_52_tool_registry()
                engine = ToolExecutionEngine(
                    registry=registry,
                    permission_manager=perm,
                    kill_switch=ks,
                    audit=audit,
                    ops_store=ops,
                )
                orch = TaskOrchestrator(
                    ops_store=ops,
                    tool_engine=engine,
                    kill_switch=ks,
                    audit=audit,
                    experience_store=exp,
                )

                task_id = orch.begin_live_task(title="Ricerca meteo", goal="Apri Chrome e cerca meteo")
                self.assertIsNotNone(task_id)
                assert task_id is not None

                step_id = orch.record_live_step(
                    task_id,
                    seq=1,
                    tool_name="web.search",
                    args={"query": "meteo domani"},
                    status="succeeded",
                    evidence="3 risultati reali ottenuti",
                )
                self.assertIsNotNone(step_id)
                final = orch.finalize_live_task(
                    task_id,
                    status="completed",
                    result_summary="Ricerca completata",
                )
                self.assertIsNotNone(final)
                assert final is not None
                self.assertEqual(final["status"], "completed")

                hints, avoided = orch.get_experience_guidance("cerca meteo", ["web.search"])
                self.assertIsInstance(hints, str)
                self.assertIsInstance(avoided, list)
            finally:
                exp.close()
                ops.close()

    @unittest.skipUnless(HAS_PYDANTIC, "pydantic non installato in questo ambiente Python")
    def test_chat_request_images_validation(self) -> None:
        from app.schemas.chat import ChatRequest

        req = ChatRequest(
            message="Cosa vedi in questa immagine?",
            images=["data:image/png;base64,iVBORw0KGgo="],
        )
        self.assertEqual(req.images, ["iVBORw0KGgo="])

    def test_chat_service_source_routes_before_planning_and_enforces_safeguards(self) -> None:
        chat_src = (BACKEND_DIR / "app" / "services" / "chat.py").read_text(encoding="utf-8")
        self.assertIn("def _run_native_tool_agent_loop(", chat_src)
        self.assertIn("_MAX_NATIVE_TOOL_ITERATIONS = 4", chat_src)
        self.assertIn("tools.discover", chat_src)
        self.assertIn("awaiting_approval", chat_src)
        self.assertIn("kill_switch", chat_src)
        self.assertIn("select_vision_model", chat_src)
        self.assertIn('user_images = tuple(getattr(request, "images", None) or ())', chat_src)
        self.assertIn("images=user_images", chat_src)
        # Verifica ordine sintattico in stream_message: _decide_routing -> _run_action_bridge_with_context -> _run_native_tool_agent_loop
        stream_idx = chat_src.index("def stream_message(")
        routing_idx = chat_src.index("self._decide_routing(", stream_idx)
        actions_idx = chat_src.index("self._run_action_bridge_with_context(", stream_idx)
        loop_idx = chat_src.index("self._run_native_tool_agent_loop(", stream_idx)
        self.assertLess(routing_idx, actions_idx)
        self.assertLess(actions_idx, loop_idx)

    def test_diagnostics_full_endpoint_exposes_5_tiers_and_13_subsystems(self) -> None:
        diag_src = (BACKEND_DIR / "app" / "api" / "v1" / "diagnostics_api.py").read_text(encoding="utf-8")
        tree = ast.parse(diag_src)
        fn_names = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.assertTrue(any("full" in n for n in fn_names))
        for field in ("implemented", "loaded", "available", "tested", "operationally_verified"):
            self.assertIn(f'"{field}"', diag_src)
        for subsystem in (
            "ollama",
            "models",
            "tool_registry",
            "tool_calling",
            "computer_perception",
            "ui_automation",
            "browser",
            "file_system",
            "task_orchestrator",
            "memory",
            "voice_engine",
            "permission_manager",
            "kill_switch",
        ):
            self.assertIn(f'"{subsystem}"', diag_src)

    @unittest.skipUnless(HAS_FASTAPI and HAS_HTTPX, "fastapi/httpx non installati")
    def test_diagnostics_full_endpoint_live_match_and_mismatch(self) -> None:
        from fastapi.testclient import TestClient

        from app.config import Settings
        from app.main import create_app
        from app.security.auth import SessionAuthConfig, SessionAuthManager

        with tempfile.TemporaryDirectory() as tmp:
            token = "test-v061-token-" + "a" * 32
            settings = Settings(
                JARVIS_DATA_DIR=tmp,
                JARVIS_AUTH_MODE="required",
                JARVIS_SESSION_TOKEN=token,
                JARVIS_INSTANCE_ID="inst-v061",
            )
            auth = SessionAuthManager(
                SessionAuthConfig(
                    auth_mode="required",
                    runtime_mode="test",
                    configured_token=token,
                    instance_id="inst-v061",
                )
            )
            app = create_app(settings=settings, auth_manager=auth)
            client = TestClient(app)
            headers = {"Authorization": f"Bearer {token}"}

            r_unauth = client.get("/api/v1/diagnostics/full")
            self.assertEqual(r_unauth.status_code, 401)

            r_match = client.get("/api/v1/diagnostics/full?frontend_version=0.6.1", headers=headers)
            self.assertEqual(r_match.status_code, 200)
            body = r_match.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["backend_version"], "0.6.1")
            self.assertTrue(body["version_match"])
            self.assertIn("checked_at", body)
            self.assertIn("component_versions", body)
            self.assertEqual(body["missing_dependencies"]["core"], [])
            self.assertEqual(len(body["subsystems"]), 13)
            self.assertGreater(body["tool_registry"]["total_tools"], 0)

            r_mismatch = client.get("/api/v1/diagnostics/full?frontend_version=0.6.0", headers=headers)
            self.assertEqual(r_mismatch.status_code, 200)
            m_body = r_mismatch.json()
            self.assertFalse(m_body["version_match"])
            self.assertIn("version", m_body["errors"])

    @unittest.skipUnless(HAS_STARLETTE and HAS_PYDANTIC, "dipendenze runtime non installate")
    def test_chat_native_tool_loop_multiturn_discover_and_kill_switch(self) -> None:
        from app.config import Settings
        from app.memory.base import MemoryContext, NoOpMemoryManager
        from app.ops_store.repository import OperationsStore
        from app.providers.base import ProviderStreamEvent, ProviderToolCall
        from app.schemas.chat import ChatRequest
        from app.security.audit import AuditService
        from app.security.path_guard import PathGuard
        from app.security.permissions import PermissionManager
        from app.services.chat import ChatService
        from app.tools.engine import ToolExecutionEngine
        from app.tools.lifecycle import KillSwitchController

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ops = OperationsStore(data_dir=tmp_path)
            try:
                audit = AuditService(ops_store=ops)
                ks = KillSwitchController(audit=audit)
                perm = PermissionManager(
                    ops_store=ops,
                    audit=audit,
                    path_guard=PathGuard(allowed_roots=[str(tmp_path)]),
                )
                registry = _build_52_tool_registry()
                engine = ToolExecutionEngine(
                    registry=registry,
                    permission_manager=perm,
                    kill_switch=ks,
                    audit=audit,
                    ops_store=ops,
                )

                seen_messages: list[list[Any]] = []
                turn = {"n": 0}

                class _MultiTurnFakeProvider:
                    name = "fake-ollama"
                    default_model = "qwen2.5:14b"

                    async def show_model(self, model_name: str) -> Any:
                        return SimpleNamespace(supports_tools=True, supports_vision=False)

                    def stream_events(self, gen_req: Any) -> Any:
                        seen_messages.append(list(gen_req.messages))
                        turn["n"] += 1
                        current = turn["n"]

                        async def _gen() -> Any:
                            if current == 1:
                                yield ProviderStreamEvent(
                                    kind="tool_calls",
                                    tool_calls=(
                                        ProviderToolCall(
                                            name="tools.discover",
                                            arguments={"query": "ricordo memoria"},
                                            call_id="c1",
                                        ),
                                    ),
                                )
                            elif current == 2:
                                yield ProviderStreamEvent(
                                    kind="tool_calls",
                                    tool_calls=(
                                        ProviderToolCall(
                                            name="memory.search",
                                            arguments={"query": "compleanno"},
                                            call_id="c2",
                                        ),
                                    ),
                                )
                            else:
                                yield ProviderStreamEvent(kind="text", text="Ho trovato il ricordo richiesto.")
                            yield ProviderStreamEvent(kind="done", model="qwen2.5:14b")

                        return _gen()

                svc = ChatService(
                    provider=_MultiTurnFakeProvider(),  # type: ignore[arg-type]
                    settings=Settings(JARVIS_DATA_DIR=tmp),
                    memory_manager=NoOpMemoryManager(),
                )
                svc.attach_action_bridge(SimpleNamespace(_tool_engine=engine, _registry=registry, _ks=ks, _orchestrator=None))

                req = ChatRequest(message="Cerca nei miei ricordi il compleanno")
                mem_ctx = MemoryContext(items=())
                block, _ctx, called = asyncio.run(
                    svc._run_native_tool_agent_loop(
                        request=req,
                        conversation_id="conv-v061",
                        memory_context=mem_ctx,
                        selected_model="qwen2.5:14b",
                        action_context_block="",
                        action_ctx=None,
                    )
                )
                self.assertTrue(called)
                self.assertGreaterEqual(len(seen_messages), 2)
                # Il risultato della tool discovery (memory.search) deve rientrare come ruolo tool al modello
                roles_turn2 = [m.role for m in seen_messages[1]]
                self.assertIn("tool", roles_turn2)
                self.assertIn("memory.search", block)

                # Kill Switch deve interrompere immediatamente il loop senza eseguire ulteriori tool
                asyncio.run(ks.trigger(reason="test_stop", actor="user"))
                turn_before = turn["n"]
                _b2, _c2, called2 = asyncio.run(
                    svc._run_native_tool_agent_loop(
                        request=req,
                        conversation_id="conv-v061-ks",
                        memory_context=mem_ctx,
                        selected_model="qwen2.5:14b",
                        action_context_block="",
                        action_ctx=None,
                    )
                )
                self.assertFalse(called2)
                self.assertEqual(turn["n"], turn_before)
            finally:
                ops.close()


class TestVersionAndPackagingCoherenceV060(unittest.TestCase):
    def test_version_061_is_aligned_everywhere(self) -> None:
        pkg = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["version"], "0.6.1")

        tauri = json.loads((REPO_ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
        self.assertEqual(tauri["version"], "0.6.1")

        cargo = (REPO_ROOT / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8")
        self.assertRegex(cargo, r'(?m)^version\s*=\s*"0\.6\.1"')

        pyproj = (BACKEND_DIR / "pyproject.toml").read_text(encoding="utf-8")
        self.assertRegex(pyproj, r'(?m)^version\s*=\s*"0\.6\.1"')

        init_py = (BACKEND_DIR / "app" / "__init__.py").read_text(encoding="utf-8")
        self.assertIn('__version__ = "0.6.1"', init_py)

        fe_ver = (REPO_ROOT / "src" / "lib" / "jarvis" / "version.ts").read_text(encoding="utf-8")
        self.assertIn('export const JARVIS_APP_VERSION = "0.6.1";', fe_ver)

        # Nessun fallback versione obsoleto nei file UI principali
        for rel in (
            "src/lib/jarvis/store.tsx",
            "src/components/jarvis/shell.tsx",
            "src/components/jarvis/agents.tsx",
            "src/components/jarvis/tasks.tsx",
            "src/components/jarvis/diagnostics-panel.tsx",
        ):
            txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"0\.5\.[123]|0\.6\.0", txt), f"Versione obsoleta residua in {rel}")

        # Verifica che gli URL openWakeWord in installer.py NON siano stati alterati
        installer = (BACKEND_DIR / "app" / "voice" / "providers" / "installer.py").read_text(encoding="utf-8")
        self.assertIn("v0.5.1", installer)

    def test_packaging_extras_spec_workflow_and_launcher(self) -> None:
        pyproj = (BACKEND_DIR / "pyproject.toml").read_text(encoding="utf-8")
        for dep in ("mss", "pillow", "pytesseract", "playwright"):
            self.assertIn(dep, pyproj)

        spec = (BACKEND_DIR / "packaging" / "jarvis_backend.spec").read_text(encoding="utf-8")
        for mod in ('"certifi"', '"mss"', '"PIL"', '"pytesseract"', '"playwright"', '"ctypes.wintypes"'):
            self.assertIn(mod, spec)

        wf = (REPO_ROOT / ".github" / "workflows" / "windows-release.yml").read_text(encoding="utf-8")
        self.assertIn("./backend[desktop,voice,vision,browser,dev]", wf)
        self.assertIn("$resp.backend_version -eq $expectedVersion", wf)
        self.assertIn("/api/v1/diagnostics/full", wf)
        self.assertIn("v0.6.1", wf)
        self.assertIn("TAURI_UPDATER_PUBLIC_KEY", wf)
        self.assertIn("TAURI_SIGNING_PRIVATE_KEY", wf)

        ps_verify = (REPO_ROOT / "scripts" / "verify-windows-runtime.ps1").read_text(encoding="utf-8")
        self.assertIn("/api/v1/diagnostics/full", ps_verify)

        bat = (REPO_ROOT / "avvia-jarvis.bat").read_text(encoding="utf-8")
        self.assertIn("/api/v1/health", bat)
        self.assertIn("backend_version", bat)


if __name__ == "__main__":
    unittest.main()
