"""Unit test per JARVIS v0.5.1 — autonomia universale, percezione, azioni, orchestratore, adapter e STT.

Eseguibili con sola stdlib:
    python3 -m unittest backend/tests/test_v051_autonomy.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

# Stub leggeri per librerie opzionali assenti in container Linux minimali.
if "pydantic" not in sys.modules:
    pydantic_stub = types.ModuleType("pydantic")
    pydantic_stub.BaseModel = object  # type: ignore[attr-defined]
    pydantic_stub.Field = lambda default=None, **_kw: default  # type: ignore[attr-defined]
    sys.modules["pydantic"] = pydantic_stub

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
    _httpx.TimeoutException = TimeoutError  # type: ignore[attr-defined]
    _httpx.ConnectError = ConnectionError  # type: ignore[attr-defined]
    sys.modules["httpx"] = _httpx

if "fastapi" not in sys.modules:
    _fa = types.ModuleType("fastapi")
    _fa_status = types.ModuleType("fastapi.status")
    _fa_status.HTTP_501_NOT_IMPLEMENTED = 501  # type: ignore[attr-defined]
    _fa_status.HTTP_503_SERVICE_UNAVAILABLE = 503  # type: ignore[attr-defined]
    _fa_status.HTTP_400_BAD_REQUEST = 400  # type: ignore[attr-defined]
    _fa_status.HTTP_404_NOT_FOUND = 404  # type: ignore[attr-defined]
    _fa_status.HTTP_409_CONFLICT = 409  # type: ignore[attr-defined]
    _fa_status.HTTP_500_INTERNAL_SERVER_ERROR = 500  # type: ignore[attr-defined]
    _fa_status.HTTP_401_UNAUTHORIZED = 401  # type: ignore[attr-defined]
    _fa_status.HTTP_403_FORBIDDEN = 403  # type: ignore[attr-defined]
    _fa_status.HTTP_413_REQUEST_ENTITY_TOO_LARGE = 413  # type: ignore[attr-defined]
    _fa_status.HTTP_422_UNPROCESSABLE_ENTITY = 422  # type: ignore[attr-defined]
    _fa_status.HTTP_429_TOO_MANY_REQUESTS = 429  # type: ignore[attr-defined]
    _fa_status.HTTP_502_BAD_GATEWAY = 502  # type: ignore[attr-defined]
    _fa_status.HTTP_504_GATEWAY_TIMEOUT = 504  # type: ignore[attr-defined]
    _fa.status = _fa_status  # type: ignore[attr-defined]
    sys.modules["fastapi"] = _fa
    sys.modules["fastapi.status"] = _fa_status

from app.agents.orchestrator import classify_failure
from app.ops_store.repository import OperationsStore
from app.services.universal_computer import (
    ConfidenceVector,
    choose_reasoning_tier,
    evaluate_confidence_escalation,
)
from app.tools.app_adapters import build_default_app_adapter_registry
from app.tools.computer_autonomy import InputControlTool
from app.tools.computer_perception import (
    ComputerPerceptionEngine,
    PerceptionScheduler,
    PerceptionSnapshot,
    ScreenMemory,
    UIElement,
    compute_virtual_screen_bounds,
    resolve_target,
    screen_to_screenshot,
    screenshot_to_screen,
)
from app.tools.lifecycle import KillSwitchController
from app.tools.ui_automation_tool import WindowsUiAutomationTool
_benchmark_spec = importlib.util.spec_from_file_location(
    "app_voice_benchmark", BACKEND_ROOT / "app" / "voice" / "benchmark.py"
)
assert _benchmark_spec is not None and _benchmark_spec.loader is not None
_benchmark_mod = importlib.util.module_from_spec(_benchmark_spec)
sys.modules[_benchmark_spec.name] = _benchmark_mod
_benchmark_spec.loader.exec_module(_benchmark_mod)
compute_cer = _benchmark_mod.compute_cer
compute_wer = _benchmark_mod.compute_wer
evaluate_transcript_pairs = _benchmark_mod.evaluate_transcript_pairs
inspect_stt_candidates = _benchmark_mod.inspect_stt_candidates
from app.web.browser_adapter import IsolatedBrowserAdapter


class TestPerceptionV051(unittest.TestCase):
    def test_sensitive_password_redaction(self) -> None:
        el_pwd = UIElement(
            element_id="uia:1",
            name="Campo testo",
            control_type="ControlType.Edit",
            is_password=True,
            value_preview="super-secret-123",
        )
        self.assertTrue(el_pwd.sensitive)
        self.assertEqual(el_pwd.value_preview, "")
        self.assertEqual(el_pwd.to_dict()["value_preview"], "")

        el_named = UIElement(
            element_id="uia:2",
            name="API key personale",
            control_type="ControlType.Edit",
            value_preview="sk-123456",
        )
        self.assertTrue(el_named.sensitive)
        self.assertEqual(el_named.value_preview, "")

    def test_multimonitor_negative_coord_conversion(self) -> None:
        monitors = [
            {"index": 0, "left": -1920, "top": 0, "right": 0, "bottom": 1080, "width": 1920, "height": 1080},
            {"index": 1, "left": 0, "top": 0, "right": 1920, "bottom": 1080, "width": 1920, "height": 1080},
        ]
        vb = compute_virtual_screen_bounds(monitors)
        self.assertEqual(vb, {"left": -1920, "top": 0, "right": 1920, "bottom": 1080, "width": 3840, "height": 1080})
        snap = PerceptionSnapshot(
            snapshot_id="s1",
            captured_at="2026-01-01T00:00:00Z",
            window_title="Test",
            monitors=monitors,
            screenshot_size={"width": 1920, "height": 540},
            dpi_scaling=1.5,
        )
        sx, sy = screenshot_to_screen(960, 270, snap)
        self.assertEqual((sx, sy), (0, 540))
        px, py = screen_to_screenshot(-1920, 0, snap)
        self.assertEqual((px, py), (0, 0))
        px2, py2 = screen_to_screenshot(sx, sy, snap)
        self.assertEqual((px2, py2), (960, 270))

    def test_resolve_priority_ordinal_position_and_ambiguity(self) -> None:
        snap = PerceptionSnapshot(
            snapshot_id="s2",
            captured_at="2026-01-01T00:00:00Z",
            window_title="Browser",
            elements=[
                UIElement(
                    element_id="uia:1",
                    name="Apri",
                    control_type="ControlType.Button",
                    automation_id="btn_open_left",
                    bounds={"left": 100, "top": 100, "right": 200, "bottom": 140},
                ),
                UIElement(
                    element_id="uia:2",
                    name="Apri",
                    control_type="ControlType.Button",
                    automation_id="btn_open_right",
                    bounds={"left": 800, "top": 100, "right": 900, "bottom": 140},
                ),
                UIElement(
                    element_id="uia:3",
                    name="Nascosto",
                    control_type="ControlType.Button",
                    visible=False,
                    bounds={"left": 10, "top": 10, "right": 50, "bottom": 30},
                ),
            ],
        )
        # 1. Riferimento stabile diretto
        r_ref = resolve_target(snap, "qualcosa", element_ref="uia:2")
        self.assertTrue(r_ref["found"])
        self.assertEqual(r_ref["strategy"], "uia_ref")
        self.assertEqual(r_ref["element"]["element_id"], "uia:2")

        # 2. Automation ID esatto
        r_aid = resolve_target(snap, "", automation_id="btn_open_left")
        self.assertTrue(r_aid["found"])
        self.assertEqual(r_aid["strategy"], "automation_id")

        # 3. Elemento ambiguo -> chiede chiarimento invece di inventare
        r_amb = resolve_target(snap, "Apri")
        self.assertFalse(r_amb["found"])
        self.assertTrue(r_amb["ambiguous"])
        self.assertIn("clarification", r_amb)

        # 4. Ordinale italiano "secondo"
        r_ord = resolve_target(snap, "secondo Apri")
        self.assertTrue(r_ord["found"])
        self.assertEqual(r_ord["element"]["element_id"], "uia:2")

        # 5. Posizionale italiano "a destra"
        r_pos = resolve_target(snap, "Apri a destra")
        self.assertTrue(r_pos["found"])
        self.assertEqual(r_pos["element"]["element_id"], "uia:2")

        # 6. Elemento nascosto ignorato
        r_hid = resolve_target(snap, "Nascosto")
        self.assertFalse(r_hid["found"])

        # 7. Vision fallback hook
        r_vis = resolve_target(
            snap,
            "Icona play",
            vision_localizer=lambda _s, q: {
                "found": True,
                "label": q,
                "bounds": {"left": 400, "top": 300, "right": 440, "bottom": 340},
                "confidence": 0.78,
            },
        )
        self.assertTrue(r_vis["found"])
        self.assertEqual(r_vis["strategy"], "vision_localization")
        self.assertEqual(r_vis["click_coords"], [420, 320])

    def test_screen_memory_redaction_and_recall(self) -> None:
        mem = ScreenMemory(max_entries=5)
        snap1 = PerceptionSnapshot(
            snapshot_id="m1",
            captured_at="2026-01-01T00:00:00Z",
            window_title="Spotify Desktop",
            elements=[
                UIElement(element_id="u1", name="Riproduci"),
                UIElement(element_id="u2", name="Password", is_password=True, value_preview="TOPSECRET"),
            ],
        )
        snap2 = PerceptionSnapshot(
            snapshot_id="m2",
            captured_at="2026-01-01T00:01:00Z",
            window_title="Visual Studio Code",
            elements=[UIElement(element_id="u3", name="Terminale")],
        )
        mem.record(snap1, action_taken="click play")
        mem.record(snap2, action_taken="open terminal")
        self.assertEqual(len(mem), 2)
        prev = mem.recall("finestra precedente")
        self.assertIsNotNone(prev)
        assert prev is not None
        self.assertEqual(prev["window_title"], "Spotify Desktop")
        self.assertNotIn("TOPSECRET", prev["summary"])
        self.assertNotIn("Password", prev["summary"])

    def test_scheduler_dedup_and_engine_status(self) -> None:
        sched = PerceptionScheduler(min_interval_s=2.0, max_staleness_s=10.0)
        ok, reason = sched.should_capture("periodic", has_snapshot=False, now_monotonic=100.0)
        self.assertTrue(ok)
        self.assertEqual(reason, "no_snapshot_yet")
        sched.mark_captured("task_start", now_monotonic=100.0)
        ok_fast, _ = sched.should_capture("periodic", has_snapshot=True, now_monotonic=100.5)
        self.assertFalse(ok_fast)
        ok_force, _ = sched.should_capture("window_change", has_snapshot=True, now_monotonic=100.5)
        self.assertTrue(ok_force)
        ok_stale, _ = sched.should_capture("periodic", has_snapshot=True, now_monotonic=115.0)
        self.assertTrue(ok_stale)

        engine = ComputerPerceptionEngine()
        st = engine.status()
        self.assertTrue(st["local_only"])
        self.assertEqual(st["screen_memory_count"], 0)


class TestActionsAndValidationV051(unittest.TestCase):
    def test_ui_automation_new_actions_validation(self) -> None:
        tool = WindowsUiAutomationTool()
        tool.validate_args({"action": "snap_window", "title": "Chrome", "position": "left"})
        tool.validate_args({"action": "move_to_monitor", "title": "Chrome", "monitor_index": 1})
        with self.assertRaises(Exception):
            tool.validate_args({"action": "snap_window", "title": "Chrome", "position": "diagonal"})
        with self.assertRaises(Exception):
            tool.validate_args({"action": "move_to_monitor", "title": "Chrome", "monitor_index": -1})

    def test_input_control_held_state_cleanup(self) -> None:
        ks = KillSwitchController()
        tool = InputControlTool(ks)
        tool.validate_args({"action": "move", "x": 100, "y": 200})
        tool.validate_args({"action": "mouse_down", "button": "left"})
        tool.validate_args({"action": "mouse_up", "button": "right"})
        tool._track_held_mouse("left", True)
        tool._track_held_key(0x11, True)
        self.assertEqual(tool.held_state(), {"mouse_buttons": ["left"], "keys": [0x11]})
        res = tool.release_all_inputs()
        self.assertEqual(tool.held_state(), {"mouse_buttons": [], "keys": []})
        if sys.platform != "win32":
            self.assertEqual(res["cleared_tracked_buttons"], ["left"])
            self.assertEqual(res["cleared_tracked_keys"], [0x11])


class TestOrchestratorAndReasoningV051(unittest.TestCase):
    def test_failure_classification(self) -> None:
        self.assertEqual(classify_failure(status="kill_switch_active"), "kill_switch")
        self.assertEqual(classify_failure(status="stale_context"), "stale_context")
        self.assertEqual(classify_failure(error_code="path_denied"), "permission_denied")
        self.assertEqual(classify_failure(status="unavailable"), "unavailable")
        self.assertEqual(classify_failure(error_code="window_not_found"), "target_not_found")
        self.assertEqual(classify_failure(error="Timeout dopo 30s"), "timeout")
        self.assertEqual(classify_failure(error_code="verification_failed"), "verification_failed")

    def test_confidence_escalation_never_overrides_permissions(self) -> None:
        low_target = ConfidenceVector(intent=0.9, action=0.8, target=0.3, safety=1.0)
        d1 = evaluate_confidence_escalation(low_target)
        self.assertEqual(d1["decision"], "fresh_perception")
        self.assertFalse(d1["permission_override_allowed"])

        amb = ConfidenceVector(intent=0.9, action=0.9, target=0.9, safety=1.0)
        d2 = evaluate_confidence_escalation(amb, ambiguous_target=True)
        self.assertEqual(d2["decision"], "clarify")

        risky = ConfidenceVector(intent=0.9, action=0.9, target=0.9, safety=0.5)
        d3 = evaluate_confidence_escalation(risky, is_high_risk=True)
        self.assertEqual(d3["decision"], "replan")

        ok = ConfidenceVector(intent=0.9, action=0.9, target=0.9, safety=1.0)
        d4 = evaluate_confidence_escalation(ok)
        self.assertEqual(d4["decision"], "proceed")
        self.assertFalse(d4["permission_override_allowed"])

    def test_choose_reasoning_tier(self) -> None:
        self.assertEqual(choose_reasoning_tier("Apri Spotify"), "fast")
        self.assertEqual(choose_reasoning_tier("Analizza i log e poi organizza i PDF"), "main")
        self.assertEqual(choose_reasoning_tier("Apri file", has_failure=True), "main")
        self.assertEqual(choose_reasoning_tier("Ciao", multi_step=True), "main")

    def test_task_step_stage_and_evidence_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = OperationsStore(db_path=Path(tmp) / "operations.db")
            try:
                task = store.create_task({"id": "t1", "title": "Test", "goal": "Verifica", "status": "pending"})
                self.assertEqual(task["id"], "t1")
                step = store.insert_task_step(
                    {
                        "id": "st1",
                        "task_id": "t1",
                        "seq": 1,
                        "agent_id": "personal_assistant",
                        "description": "Osserva finestra",
                        "status": "pending",
                        "stage": "planning",
                        "evidence": "",
                    }
                )
                self.assertEqual(step["stage"], "planning")
                updated = store.update_task_step(
                    "st1",
                    status="completed",
                    stage="task_verified",
                    evidence="Finestra attiva verificata con token sk-1234567890abcdef123456",
                )
                self.assertIsNotNone(updated)
                assert updated is not None
                self.assertEqual(updated["stage"], "task_verified")
                self.assertIn("Finestra attiva verificata", updated["evidence"])
                self.assertNotIn("sk-1234567890abcdef123456", updated["evidence"])
            finally:
                close = getattr(store, "close", None)
                if callable(close):
                    close()


class TestAdaptersBrowserAndVoiceV051(unittest.TestCase):
    def test_app_adapter_registry(self) -> None:
        reg = build_default_app_adapter_registry()
        adapters = reg.list_adapters()
        ids = {a["app_id"] for a in adapters}
        self.assertTrue({"spotify", "browser", "discord", "explorer_office"}.issubset(ids))
        discord = reg.resolve_by_name("Discord")
        self.assertIsNotNone(discord)
        assert discord is not None
        self.assertTrue(discord.draft_only)
        self.assertFalse(reg.supports("Discord", "send_message"))
        self.assertTrue(reg.supports("Chrome", "accessibility_tree"))
        office = reg.resolve_by_name("Word")
        self.assertIsNotNone(office)
        assert office is not None
        self.assertTrue(office.path_guard_required)

    def test_browser_adapter_new_methods_honest_when_closed(self) -> None:
        adapter = IsolatedBrowserAdapter(data_dir=None)
        adapter._record_history("https://example.org", "Example")
        self.assertEqual(len(adapter.history()), 1)
        self.assertEqual(adapter.history()[0]["url"], "https://example.org")

        state = asyncio.run(adapter.page_state())
        self.assertFalse(state["ok"])
        self.assertEqual(state["status"], "unavailable")
        self.assertTrue(state["tainted"])

        a11y = asyncio.run(adapter.accessibility_tree())
        self.assertFalse(a11y["ok"])
        self.assertTrue(a11y["tainted"])

        scr = asyncio.run(adapter.scroll(direction="down", amount=300))
        self.assertFalse(scr["ok"])

    def test_stt_benchmark_math_and_honesty(self) -> None:
        self.assertEqual(compute_wer("Apri Spotify subito!", "apri spotify subito"), 0.0)
        self.assertGreater(compute_wer("apri il browser", "chiudi il browser"), 0.0)
        self.assertEqual(compute_cer("ciao", "ciao"), 0.0)
        ev = evaluate_transcript_pairs([("apri spotify", "apri spotify"), ("metti in pausa", "metti pausa")])
        self.assertEqual(ev["sample_count"], 2)
        self.assertIsNotNone(ev["avg_wer"])
        info = inspect_stt_candidates()
        self.assertFalse(info["benchmark_executed"])
        for c in info["candidates"]:
            self.assertIsNone(c["measured_wer_it"])


if __name__ == "__main__":
    unittest.main()
