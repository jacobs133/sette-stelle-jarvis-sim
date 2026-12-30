"""Suite di generalizzazione, autonomia e integrazione consolidata (JARVIS v0.5.2).

Misura separatamente:
- comprensione dell'intento (anche parafrasato o non previsto)
- pianificazione multi-step e traccia degli 11 stadi cognitivi
- selezione tool reale (rifiuto di tool inventati)
- esecuzione e download browser isolato end-to-end (con sanitizzazione e verifica disco)
- gestione errori e recupero adattivo guidato dalle esperienze
- sicurezza (Kill Switch, taint web, permessi HIGH invariati)
- coesistenza vocale Push-to-Talk + Wake Word e barge-in
- routing locale (multi-step planning + purpose_hint fast)
- onestà della risposta finale
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import types

if "starlette" not in sys.modules:
    _st = types.ModuleType("starlette")
    _st_mw = types.ModuleType("starlette.middleware")
    _st_mw_base = types.ModuleType("starlette.middleware.base")
    _st_mw_base.BaseHTTPMiddleware = object  # type: ignore[attr-defined]
    _st_req = types.ModuleType("starlette.requests")
    _st_req.Request = object  # type: ignore[attr-defined]
    _st_res = types.ModuleType("starlette.responses")
    _st_res.JSONResponse = object  # type: ignore[attr-defined]
    _st_res.Response = object  # type: ignore[attr-defined]
    _st_types = types.ModuleType("starlette.types")
    _st_types.ASGIApp = object  # type: ignore[attr-defined]
    sys.modules["starlette"] = _st
    sys.modules["starlette.middleware"] = _st_mw
    sys.modules["starlette.middleware.base"] = _st_mw_base
    sys.modules["starlette.requests"] = _st_req
    sys.modules["starlette.responses"] = _st_res
    sys.modules["starlette.types"] = _st_types

if "fastapi" not in sys.modules:
    _fa = types.ModuleType("fastapi")
    _fa_status = types.SimpleNamespace(
        HTTP_400_BAD_REQUEST=400,
        HTTP_401_UNAUTHORIZED=401,
        HTTP_403_FORBIDDEN=403,
        HTTP_404_NOT_FOUND=404,
        HTTP_409_CONFLICT=409,
        HTTP_422_UNPROCESSABLE_ENTITY=422,
        HTTP_500_INTERNAL_SERVER_ERROR=500,
        HTTP_501_NOT_IMPLEMENTED=501,
        HTTP_502_BAD_GATEWAY=502,
        HTTP_503_SERVICE_UNAVAILABLE=503,
        HTTP_504_GATEWAY_TIMEOUT=504,
    )
    _fa.status = _fa_status  # type: ignore[attr-defined]
    sys.modules["fastapi"] = _fa

from app.memory.experience_store import ExperienceStore
from app.routing.classifier import classify_task
from app.services.universal_computer import (
    ExecutionOutcome,
    PlannedAction,
    ReasoningContext,
    UniversalComputerPlanner,
    build_cognitive_stage_trace,
    verify_tool_result,
)
import importlib.util

from app.tools.app_adapters import build_default_app_adapter_registry
from app.web.browser_adapter import IsolatedBrowserAdapter

_added_voice_stubs: list[str] = []
if "app.voice" not in sys.modules:
    _voice_pkg = types.ModuleType("app.voice")
    _voice_pkg.__path__ = [str(BACKEND_DIR / "app" / "voice")]  # type: ignore[attr-defined]
    sys.modules["app.voice"] = _voice_pkg
    _added_voice_stubs.append("app.voice")
if "app.voice.providers" not in sys.modules:
    _vp_pkg = types.ModuleType("app.voice.providers")
    _vp_pkg.__path__ = [str(BACKEND_DIR / "app" / "voice" / "providers")]  # type: ignore[attr-defined]
    sys.modules["app.voice.providers"] = _vp_pkg
    _added_voice_stubs.append("app.voice.providers")

from app.voice.providers.turn_manager import VoiceTurnManager

for _stub_name in _added_voice_stubs:
    sys.modules.pop(_stub_name, None)


class _FakeProvider:
    def __init__(self, reply_text: str) -> None:
        self.reply_text = reply_text
        self.prompts: list[str] = []

    async def generate(self, req: Any) -> Any:
        msgs = getattr(req, "messages", [])
        self.prompts.append("\n".join(str(getattr(m, "content", "")) for m in msgs))
        return SimpleNamespace(text=self.reply_text)


class _FakeRegistry:
    def __init__(self, tools: list[dict[str, Any]]) -> None:
        self._by_name = {t["name"]: t for t in tools}

    def list_catalog(self) -> list[dict[str, Any]]:
        return list(self._by_name.values())

    def get(self, name: str) -> dict[str, Any] | None:
        return self._by_name.get(name)


class _FakeDownload:
    def __init__(self, suggested_filename: str, payload: bytes) -> None:
        self.suggested_filename = suggested_filename
        self._payload = payload

    async def save_as(self, path: str) -> None:
        Path(path).write_bytes(self._payload)


class _FakeDownloadContext:
    def __init__(self, download_obj: _FakeDownload) -> None:
        self.value = self._get_value(download_obj)

    @staticmethod
    async def _get_value(dl: _FakeDownload) -> _FakeDownload:
        return dl

    async def __aenter__(self) -> _FakeDownloadContext:
        return self

    async def __aexit__(self, *_args: Any) -> bool:
        return False


class _FakeLocator:
    def __init__(self) -> None:
        self.clicked = False

    @property
    def first(self) -> _FakeLocator:
        return self

    async def click(self, timeout: int = 15000) -> None:
        self.clicked = True


class _FakePage:
    def __init__(self, download_obj: _FakeDownload) -> None:
        self._dl = download_obj
        self.locator_obj = _FakeLocator()

    def expect_download(self, timeout: int = 20000) -> _FakeDownloadContext:
        return _FakeDownloadContext(self._dl)

    def locator(self, _selector: str) -> _FakeLocator:
        return self.locator_obj


class GeneralizationV052Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_planner_rejects_hallucinated_tools_and_injects_experience_hints(self) -> None:
        registry = _FakeRegistry(
            [
                {
                    "name": "os.list_windows",
                    "description": "Elenca finestre aperte",
                    "risk_level": "low",
                    "parameters_schema": {"properties": {"limit": {"type": "integer"}}},
                    "availability": {"available": True},
                },
                {
                    "name": "os.app_action",
                    "description": "Azioni app dedicate",
                    "risk_level": "medium",
                    "parameters_schema": {"properties": {"app": {"type": "string"}, "action": {"type": "string"}}},
                    "availability": {"available": True},
                },
            ]
        )
        # Il modello propone un tool inesistente e uno valido: solo quello valido deve passare.
        fake_reply = json.dumps(
            [
                {"tool": "magic.invented_tool", "args": {}, "reason": "non esiste"},
                {"tool": "os.list_windows", "args": {"limit": 10}, "reason": "osservare stato"},
            ]
        )
        provider = _FakeProvider(fake_reply)
        planner = UniversalComputerPlanner()
        ctx = ReasoningContext(
            history=[{"role": "user", "content": "Ho troppe cose aperte"}],
            experience_hints="ESPERIENZA PASSATA: osservare sempre prima con os.list_windows.",
            avoided_strategies=[{"tool_name": "os.ui_automation", "reason": "fallimenti ripetuti"}],
        )
        actions = asyncio.run(
            planner.plan_goal(
                "Capire cosa sta ingombrando lo schermo",
                registry=registry,
                provider=provider,
                context=ctx,
            )
        )
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].tool, "os.list_windows")
        self.assertIn("os.list_windows", provider.prompts[0])
        self.assertIn("Strategie da evitare", provider.prompts[0])
        self.assertIn("os.ui_automation", provider.prompts[0])

    def test_replan_excludes_failed_strategy_and_passes_experience_hints(self) -> None:
        registry = _FakeRegistry(
            [
                {"name": "browser.click", "description": "Click DOM", "risk_level": "high", "parameters_schema": {"properties": {}}, "availability": {"available": True}},
                {"name": "browser.accessibility", "description": "Albero accessibilità", "risk_level": "low", "parameters_schema": {"properties": {}}, "availability": {"available": True}},
            ]
        )
        provider = _FakeProvider(
            json.dumps(
                [
                    {"tool": "browser.click", "args": {"selector": "#btn"}, "reason": "riprovo uguale"},
                    {"tool": "browser.accessibility", "args": {"max_nodes": 60}, "reason": "ispezionare nodi"},
                ]
            )
        )
        planner = UniversalComputerPlanner()
        alt = asyncio.run(
            planner.replan_after_failure(
                "Premere conferma sul modulo",
                failed_action=PlannedAction(tool="browser.click", args={"selector": "#btn"}, reason="click"),
                error_summary="timeout selettore",
                registry=registry,
                provider=provider,
                experience_hints="WORKAROUND: usare browser.accessibility per trovare il nodo reale.",
            )
        )
        self.assertEqual(len(alt), 1)
        self.assertEqual(alt[0].tool, "browser.accessibility")
        self.assertIn("WORKAROUND", provider.prompts[0])

    def test_cognitive_11_stage_trace_reports_honest_recovery(self) -> None:
        outcomes = [
            ExecutionOutcome(
                tool="os.open_app",
                args={"app": "spoty"},
                status="failed",
                verified=False,
                error="app_not_found",
            ),
            ExecutionOutcome(
                tool="os.app_action",
                args={"app": "spotify", "action": "open"},
                status="succeeded",
                verified=True,
                adapted_from="os.open_app",
                evidence="Spotify aperto",
            ),
        ]
        trace = build_cognitive_stage_trace(
            goal="Apri la mia musica",
            context_loaded=True,
            planned_actions=outcomes,
            outcomes=outcomes,
            final_status="partial",
        )
        self.assertEqual(len(trace["stages"]), 11)
        self.assertEqual(trace["stages"]["2_context_memory"], "loaded")
        self.assertEqual(trace["stages"]["10_verification_correction"], "unverified_or_failed")

    def test_browser_download_end_to_end_sanitizes_and_verifies_disk(self) -> None:
        downloads_dir = self.tmp_dir / "browser_downloads"
        adapter = IsolatedBrowserAdapter(data_dir=self.tmp_dir)

        # Quando la sessione è chiusa -> unavailable onesto.
        closed_res = asyncio.run(adapter.download(selector="a.dl"))
        self.assertFalse(closed_res["ok"])
        self.assertEqual(closed_res["status"], "unavailable")

        # Sanitizzazione traversal e nomi riservati Windows.
        self.assertEqual(
            IsolatedBrowserAdapter._sanitize_download_filename("../../evil:file?.pdf"),
            "evil_file_.pdf",
        )
        self.assertTrue(
            IsolatedBrowserAdapter._sanitize_download_filename("CON.txt").startswith("file_")
        )

        # Download reale su disco con warning per eseguibile (mai auto-run).
        adapter._open = True
        adapter._current_url = "https://example.org/releases"
        adapter._page = _FakePage(_FakeDownload("../installer.exe", b"MZ-FAKE-PAYLOAD-1234"))
        res1 = asyncio.run(adapter.download(selector="a.installer"))
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["status"], "succeeded")
        self.assertTrue(res1["verified"])
        self.assertTrue(res1["executable_warning"])
        self.assertTrue(res1["tainted"])
        self.assertEqual(res1["taint_sources"], ["web"])
        p1 = Path(res1["path"])
        self.assertEqual(p1.parent, downloads_dir.resolve())
        self.assertEqual(p1.read_bytes(), b"MZ-FAKE-PAYLOAD-1234")

        # Secondo download con stesso nome -> collision naming sicuro senza sovrascrivere.
        res2 = asyncio.run(adapter.download(selector="a.installer"))
        self.assertTrue(res2["ok"])
        self.assertNotEqual(res1["path"], res2["path"])
        self.assertTrue(Path(res2["path"]).exists())

        # Adapter registry dichiara download supportato.
        app_reg = build_default_app_adapter_registry()
        self.assertTrue(app_reg.supports("chrome", "download"))
        self.assertTrue(app_reg.supports("edge", "download"))

    def test_voice_turn_manager_dual_ptt_wake_word_and_barge_in(self) -> None:
        tm = VoiceTurnManager(
            mode="push_to_talk",
            voice_enabled=True,
            mic_enabled=True,
            push_to_talk_enabled=True,
            wake_word_enabled=True,
            follow_up_window_s=10.0,
        )
        # All'avvio con wake_word_enabled=True in modalità PTT -> pronto in wake_listening.
        snap = tm.snapshot()
        self.assertEqual(snap["state"], "wake_listening")
        self.assertTrue(snap["ptt_always_available"])

        # Barge-in mentre parla -> torna in active_listening con finestra follow-up attiva.
        tm.handle_event("ptt_start")
        tm.handle_event("ptt_end")
        tm.handle_event("start_speaking")
        bi = tm.handle_event("barge_in")
        self.assertEqual(bi["state"], "active_listening")
        self.assertGreater(bi["follow_up_remaining_s"], 0.0)

        # Fine risposta vocale -> torna a wake_listening (NON idle!) se Wake Word è attivo.
        done = tm.handle_event("finish_speaking")
        self.assertEqual(done["state"], "wake_listening")

        # Scadenza finestra follow-up dopo barge-in -> torna in wake_listening.
        tm.handle_event("barge_in")
        tm._active_until_ts = 1.0  # forza scadenza immediata
        expired = tm.handle_event("idle_tick")
        self.assertEqual(expired["state"], "wake_listening")

    def test_model_router_classifier_handles_multistep_autonomous_requests(self) -> None:
        c = classify_task("Apri Chrome e poi cerca la documentazione Python, dopo verifica che sia pronta.")
        self.assertEqual(c.category, "multistep_tasks")
        self.assertTrue(c.requires_reasoning)
        self.assertGreaterEqual(c.complexity, 0.7)

    def test_verify_tool_result_blocks_false_success_on_unverified_open(self) -> None:
        status, _stage, verified, _ev = verify_tool_result(
            "os.open_app",
            {"app": "spotify"},
            SimpleNamespace(ok=True, status="ok", data={"verified": False}, summary="Avvio richiesto"),
        )
        self.assertEqual(status, "partially_completed")
        self.assertFalse(verified)


if __name__ == "__main__":
    unittest.main()
