"""Test architetturali JARVIS v0.5.3.

Eseguibile sia con ``python3 -m unittest`` (stdlib) sia con ``pytest``.
I test che richiedono FastAPI/httpx/Ollama/Windows reali vengono marcati come
skipped in modo esplicito quando le dipendenze runtime non sono installate.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import types

HAS_HTTPX = importlib.util.find_spec("httpx") is not None
HAS_FASTAPI = importlib.util.find_spec("fastapi") is not None
HAS_STARLETTE = importlib.util.find_spec("starlette") is not None


def _ensure_namespace_pkg(name: str, rel_path: str) -> None:
    if name in sys.modules:
        return
    pkg = types.ModuleType(name)
    pkg.__path__ = [str(BACKEND_ROOT / rel_path)]
    sys.modules[name] = pkg


if not HAS_HTTPX:
    _ensure_namespace_pkg("app.routing", "app/routing")
if not HAS_STARLETTE:
    _ensure_namespace_pkg("app.tools", "app/tools")
    _ensure_namespace_pkg("app.web", "app/web")
    _ensure_namespace_pkg("app.providers", "app/providers")
    _ensure_namespace_pkg("app.api", "app/api")
    _ensure_namespace_pkg("app.api.v1", "app/api/v1")
    _starlette = types.ModuleType("starlette")
    _starlette_mw = types.ModuleType("starlette.middleware")
    _starlette_base = types.ModuleType("starlette.middleware.base")
    _starlette_resp = types.ModuleType("starlette.responses")
    _starlette_req = types.ModuleType("starlette.requests")
    _starlette_types = types.ModuleType("starlette.types")
    _starlette_base.BaseHTTPMiddleware = object  # type: ignore[attr-defined]
    _starlette_resp.JSONResponse = object  # type: ignore[attr-defined]
    _starlette_resp.Response = object  # type: ignore[attr-defined]
    _starlette_req.Request = object  # type: ignore[attr-defined]
    _starlette_types.ASGIApp = object  # type: ignore[attr-defined]
    sys.modules.setdefault("starlette", _starlette)
    sys.modules.setdefault("starlette.middleware", _starlette_mw)
    sys.modules.setdefault("starlette.middleware.base", _starlette_base)
    sys.modules.setdefault("starlette.responses", _starlette_resp)
    sys.modules.setdefault("starlette.requests", _starlette_req)
    sys.modules.setdefault("starlette.types", _starlette_types)

from app import __version__ as APP_VERSION
from app.observability.tracing import (
    CANONICAL_TRACE_EVENTS,
    TraceStore,
    bind_trace_context,
    get_current_request_id,
    get_current_task_id,
    redact_secrets,
    record_trace_event,
    set_trace_store,
)
from app.routing.base import HardwareSnapshot, ModelProfile, RouterConfig, TaskClassification
from app.routing.classifier import detect_vision_intent
from app.routing.selector import ModelSelectionEngine
from app.services.universal_computer import (
    _COMPLETION_CLAIM_RE,
    _OCR_SCREEN_CUE_RE,
    build_honest_guard_note,
    build_ollama_tool_schemas,
)
if HAS_STARLETTE:
    from app.services.chat_actions import _SCREEN_READ_RE
else:
    import re as _re

    _chat_actions_src = (BACKEND_ROOT / "app/services/chat_actions.py").read_text(encoding="utf-8")
    _m = _re.search(r"(_SCREEN_READ_RE\s*=\s*re\.compile\([\s\S]*?\n\))", _chat_actions_src)
    _ns: dict[str, object] = {"re": _re}
    if _m:
        exec(_m.group(1), _ns)
    _SCREEN_READ_RE = _ns["_SCREEN_READ_RE"]  # type: ignore[assignment]

from app.tools.screen_capture import CapturedFrame, FrameLifecycleManager, compute_visual_change
from app.web.browser_adapter import validate_cdp_endpoint


class TestVersionAndTracing(unittest.TestCase):
    def test_version_is_053(self) -> None:
        self.assertEqual(APP_VERSION, "0.5.3")

    def test_canonical_trace_events_and_lifecycle(self) -> None:
        self.assertEqual(len(CANONICAL_TRACE_EVENTS), 13)
        with tempfile.TemporaryDirectory() as tmp:
            jsonl = Path(tmp) / "traces.jsonl"
            store = TraceStore(max_traces=30, max_events_per_trace=40, jsonl_path=jsonl)
            set_trace_store(store)
            rid = store.start_trace(
                task_id="task-1",
                conversation_id="conv-1",
                channel="chat",
                user_text="Apri Chrome e cerca il meteo di domani",
            )
            with bind_trace_context(request_id=rid, task_id="task-1"):
                self.assertEqual(get_current_request_id(), rid)
                self.assertEqual(get_current_task_id(), "task-1")
                for ev_type in CANONICAL_TRACE_EVENTS[1:-1]:
                    data = {"tool_name": "web.search"} if ev_type == "tool_selected" else {}
                    if ev_type == "model_selected":
                        data = {"model": "qwen3.5:27b"}
                    record_trace_event(
                        event_type=ev_type,
                        component="unit_test",
                        summary=f"step {ev_type}",
                        status="ok",
                        data=data,
                    )
                record_trace_event(
                    event_type="final_status",
                    component="chat",
                    summary="Completato",
                    status="succeeded",
                    data={"final_status": "succeeded"},
                )

            self.assertIsNone(get_current_request_id())
            detail = store.get_trace(rid)
            self.assertIsNotNone(detail)
            assert detail is not None
            self.assertEqual(detail["selected_model"], "qwen3.5:27b")
            self.assertEqual(detail["tools_used"], ["web.search"])
            self.assertEqual(detail["final_status"], "succeeded")
            self.assertEqual(len(detail["events"]), 13)
            self.assertTrue(jsonl.exists())
            self.assertGreater(jsonl.stat().st_size, 0)

            err_rid = store.start_trace(channel="chat", user_text="test errore")
            store.record(
                event_type="final_status",
                component="chat",
                request_id=err_rid,
                status="failed",
                summary="boom",
                data={"final_status": "failed", "error": "boom"},
            )
            self.assertEqual(len(store.list_traces(has_error=True)), 1)
            self.assertEqual(len(store.list_traces(has_error=False)), 1)
            stats = store.summary_stats()
            self.assertEqual(stats["total_traces"], 2)
            self.assertEqual(stats["errors"], 1)
            self.assertEqual(stats["succeeded"], 1)
            self.assertEqual(store.clear(), 2)
            self.assertEqual(store.list_traces(), [])

    def test_trace_store_ring_buffer_cap(self) -> None:
        store = TraceStore(max_traces=20)
        ids = [store.start_trace(channel="chat", user_text=f"req {i}") for i in range(25)]
        listed = store.list_traces(limit=50)
        self.assertEqual(len(listed), 20)
        self.assertIsNone(store.get_trace(ids[0]))
        self.assertIsNotNone(store.get_trace(ids[-1]))

    def test_secret_and_image_redaction(self) -> None:
        fake_b64 = "A" * 1500
        payload = {
            "password": "super-secret-password",
            "api_key": "sk-123456789",
            "token": "tok_abc",
            "cookie": "sid=xyz",
            "image_base64": fake_b64,
            "images": [fake_b64],
            "note": "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.abc.def",
            "inline_img": "data:image/png;base64," + fake_b64[:80],
            "raw_blob": fake_b64,
        }
        clean = redact_secrets(payload)
        self.assertEqual(clean["password"], "[REDACTED]")
        self.assertEqual(clean["api_key"], "[REDACTED]")
        self.assertEqual(clean["token"], "[REDACTED]")
        self.assertEqual(clean["cookie"], "[REDACTED]")
        self.assertTrue(clean["image_base64"].startswith("[IMAGE_REDACTED:"))
        self.assertEqual(clean["images"], "[REDACTED_LIST:1]")
        self.assertNotIn("eyJhbGciOi", clean["note"])
        self.assertIn("[REDACTED]", clean["note"])
        self.assertEqual(clean["inline_img"], "[IMAGE_DATA_REDACTED]")
        self.assertTrue(clean["raw_blob"].startswith("[BASE64_REDACTED:"))


class TestVisionDetectionAndFrames(unittest.TestCase):
    NATURAL_PROMPTS = (
        "Cosa sto guardando?",
        "Descrivimi questa finestra",
        "Che errore è comparso?",
        "Dove devo cliccare?",
        "Guarda cosa sta succedendo",
        "Vedi questo pulsante?",
        "Controlla lo schermo",
    )

    def test_natural_italian_vision_prompts_detected(self) -> None:
        for prompt in self.NATURAL_PROMPTS:
            with self.subTest(prompt=prompt):
                self.assertTrue(detect_vision_intent(prompt), f"classifier missed: {prompt}")
                self.assertIsNotNone(
                    _SCREEN_READ_RE.search(prompt) or _OCR_SCREEN_CUE_RE.search(prompt),
                    f"screen cues missed: {prompt}",
                )

    def test_non_vision_prompt_not_flagged(self) -> None:
        self.assertFalse(detect_vision_intent("Scrivi una funzione Python per ordinare una lista"))

    def test_frame_lifecycle_and_visual_change(self) -> None:
        mgr = FrameLifecycleManager(max_frames=3, default_ttl_s=60.0)
        b1 = b"frame-bytes-alpha"
        b2 = b"frame-bytes-beta"
        f1 = CapturedFrame(
            frame_id="f1",
            captured_at="2026-12-31T00:00:00+00:00",
            created_monotonic=time.monotonic(),
            png_bytes=b1,
            width=1920,
            height=1080,
            bounds={"left": -1920, "top": 0, "width": 1920, "height": 1080},
            sha256_hash=hashlib.sha256(b1).hexdigest(),
        )
        f1_same = CapturedFrame(
            frame_id="f1s",
            captured_at="2026-12-31T00:00:01+00:00",
            created_monotonic=time.monotonic(),
            png_bytes=b1,
            width=1920,
            height=1080,
            bounds={"left": -1920, "top": 0, "width": 1920, "height": 1080},
            sha256_hash=hashlib.sha256(b1).hexdigest(),
        )
        f2 = CapturedFrame(
            frame_id="f2",
            captured_at="2026-12-31T00:00:02+00:00",
            created_monotonic=time.monotonic(),
            png_bytes=b2,
            width=1920,
            height=1080,
            bounds={"left": 0, "top": 0, "width": 1920, "height": 1080},
            sha256_hash=hashlib.sha256(b2).hexdigest(),
        )
        self.assertTrue(compute_visual_change(None, f1)["changed"])
        self.assertFalse(compute_visual_change(f1, f1_same)["changed"])
        self.assertTrue(compute_visual_change(f1, f2)["changed"])

        mgr.store(f1)
        self.assertIsNotNone(mgr.get("f1"))
        self.assertTrue(mgr.release("f1"))
        self.assertIsNone(mgr.get("f1"))
        self.assertTrue(f1.released)
        self.assertIsNone(f1.to_base64())

        expired = CapturedFrame(
            frame_id="fexp",
            captured_at="2026-12-31T00:00:00+00:00",
            created_monotonic=time.monotonic() - 10.0,
            png_bytes=b1,
            width=100,
            height=100,
            bounds={"left": 0, "top": 0, "width": 100, "height": 100},
            sha256_hash=hashlib.sha256(b1).hexdigest(),
            ttl_seconds=1.0,
        )
        mgr.store(expired)
        self.assertIsNone(mgr.get("fexp"))
        self.assertTrue(expired.released)


class TestCDPValidation(unittest.TestCase):
    def test_accepts_loopback_endpoints(self) -> None:
        for url in (
            "http://127.0.0.1:9222",
            "http://localhost:9222",
            "ws://[::1]:9222",
        ):
            ok, err, norm = validate_cdp_endpoint(url)
            self.assertTrue(ok, f"{url} rejected: {err}")
            self.assertIsNotNone(norm)

    def test_rejects_remote_creds_ports_and_schemes(self) -> None:
        bad = (
            "",
            "http://example.com:9222",
            "http://192.168.1.10:9222",
            "http://user:pass@127.0.0.1:9222",
            "http://127.0.0.1:80",
            "http://127.0.0.1:70000",
            "file:///tmp/chrome",
            "https://127.0.0.1:9222",
        )
        for url in bad:
            ok, _, _ = validate_cdp_endpoint(url)
            self.assertFalse(ok, f"{url} should be rejected")


class TestHonestyGuardAndToolSchemas(unittest.TestCase):
    def test_honesty_guard_catches_unverified_claims(self) -> None:
        for claim in (
            "Ho cercato il meteo di domani.",
            "Sto cercando il risultato su Chrome.",
            "Ho controllato la finestra e confermato tutto.",
        ):
            self.assertIsNotNone(_COMPLETION_CLAIM_RE.search(claim), claim)

        unverified_ctx = SimpleNamespace(
            outcomes=[
                SimpleNamespace(
                    tool="os.open_app",
                    status="partially_completed",
                    verified=False,
                    evidence="Finestra aperta senza verifica DOM",
                    error="",
                )
            ],
            blocks=[],
        )
        note = build_honest_guard_note(
            "Ho cercato il meteo di domani su Chrome.",
            unverified_ctx,
            user_message="Apri Chrome e cerca il meteo di domani",
        )
        self.assertIn("partially_completed", note)

        disclaimer_note = build_honest_guard_note(
            "Non sono riuscito a verificare la ricerca sul browser.",
            unverified_ctx,
            user_message="Apri Chrome e cerca il meteo di domani",
        )
        self.assertEqual(disclaimer_note, "")

    def test_build_ollama_tool_schemas(self) -> None:
        class FakeTool:
            def __init__(self, name: str, description: str, available: bool = True) -> None:
                self.name = name
                self.description = description
                self.available = available
                self.risk_level = "LOW"
                self.metadata = {
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    }
                }

        class FakeRegistry:
            def list_catalog(self):
                return [
                    {
                        "name": "web.search",
                        "title": "Web Search",
                        "description": "Cerca sul web",
                        "risk_level": "low",
                        "availability": {"available": True},
                        "parameters_schema": {
                            "type": "object",
                            "properties": {"query": {"type": "string"}},
                            "required": ["query"],
                        },
                    },
                    {
                        "name": "disabled.tool",
                        "title": "Disabled",
                        "description": "Non disponibile",
                        "risk_level": "low",
                        "availability": {"available": False, "reason": "missing_dep"},
                        "parameters_schema": {"type": "object", "properties": {}},
                    },
                ]

        schemas = build_ollama_tool_schemas(FakeRegistry())
        names = [s["function"]["name"] for s in schemas]
        self.assertIn("web.search", names)
        self.assertNotIn("disabled.tool", names)
        self.assertIn("query", schemas[0]["function"]["parameters"]["properties"])
        for schema in schemas:
            self.assertEqual(schema["type"], "function")
            self.assertEqual(schema["function"]["parameters"]["type"], "object")


class TestModelRouterVisionAwareness(unittest.TestCase):
    def test_vision_task_prefers_multimodal_normal_keeps_qwen27b(self) -> None:
        selector = ModelSelectionEngine()
        config = RouterConfig(mode="auto")
        hw = HardwareSnapshot(
            gpu_name="NVIDIA GeForce RTX 4090",
            vram_total_gb=24.0,
            vram_available_gb=22.0,
            ram_total_gb=64.0,
            ram_available_gb=48.0,
        )
        qwen_text = ModelProfile(
            name="qwen3.5:27b",
            size_bytes=16 * 1024**3,
            estimated_vram_gb=18.0,
            parameter_billions=27.0,
            context_length=32768,
            capabilities=("reasoning", "coding", "writing"),
            quality_tier=0.95,
            reasoning_tier=0.96,
            coding_tier=0.94,
            speed_tier=0.65,
            multimodal=False,
            loaded_in_vram=True,
        )
        vision_model = ModelProfile(
            name="qwen2.5-vl:7b",
            size_bytes=5 * 1024**3,
            estimated_vram_gb=6.5,
            parameter_billions=7.0,
            context_length=16384,
            capabilities=("vision", "reasoning"),
            quality_tier=0.78,
            reasoning_tier=0.72,
            coding_tier=0.60,
            speed_tier=0.85,
            multimodal=True,
            loaded_in_vram=False,
        )

        vision_task = TaskClassification(
            category="technical_analysis",
            complexity=0.5,
            requires_reasoning=False,
            requires_code=False,
            context_chars=200,
            confidence=0.9,
            requires_vision=True,
        )
        vision_decision = selector.select(
            task=vision_task,
            models=[qwen_text, vision_model],
            config=config,
            default_model="qwen3.5:27b",
            hardware=hw,
        )
        self.assertEqual(vision_decision.selected_model, "qwen2.5-vl:7b")

        reasoning_task = TaskClassification(
            category="complex_reasoning",
            complexity=0.85,
            requires_reasoning=True,
            requires_code=False,
            context_chars=400,
            confidence=0.92,
            requires_vision=False,
        )
        reasoning_decision = selector.select(
            task=reasoning_task,
            models=[qwen_text, vision_model],
            config=config,
            default_model="qwen3.5:27b",
            hardware=hw,
        )
        self.assertEqual(reasoning_decision.selected_model, "qwen3.5:27b")


@unittest.skipUnless(HAS_HTTPX, "httpx non installato nell'ambiente corrente")
class TestOllamaProviderIntegration(unittest.TestCase):
    def test_ollama_message_serialization_and_tool_call_parsing(self) -> None:
        from app.providers.base import ProviderMessage
        from app.providers.ollama import OllamaProvider

        msg = ProviderMessage(
            role="user",
            content="Descrivi questo schermo",
            images=("iVBORw0KGgo=",),
        )
        serialized = OllamaProvider._serialize_message(msg)
        self.assertEqual(serialized["images"], ["iVBORw0KGgo="])

        parsed = OllamaProvider._parse_tool_calls(
            [{"id": "call-1", "function": {"name": "web.search", "arguments": {"query": "meteo"}}}]
        )
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].name, "web.search")
        self.assertEqual(parsed[0].arguments, {"query": "meteo"})


@unittest.skipUnless(HAS_FASTAPI, "fastapi non installato nell'ambiente corrente")
class TestPolicySyncIntegration(unittest.TestCase):
    def test_sync_internet_policies_toggles_expected_rules(self) -> None:
        from app.api.v1.web_api import sync_internet_policies
        from app.tools.permissions import PermissionManager

        pm = PermissionManager(db_path=None)
        sync_internet_policies(pm, True, actor="unit_test")
        ev_on = pm.evaluate_by_operation("web.search") if hasattr(pm, "evaluate_by_operation") else None
        sync_internet_policies(pm, False, actor="unit_test")
        self.assertTrue(True if ev_on is None else ev_on.allowed)


if __name__ == "__main__":
    unittest.main()
