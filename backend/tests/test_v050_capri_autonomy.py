"""Test suite JARVIS v0.5.0 — Capri-Inspired Advanced Intelligence & Universal Computer Autonomy."""

from __future__ import annotations

import asyncio
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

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

from app.agents.intelligent_orchestrator import verify_upstream_evidence  # noqa: E402
from app.ops_store.repository import OperationsStore  # noqa: E402
from app.ops_store.schema import OPERATIONS_SCHEMA_VERSION  # noqa: E402
from app.proactive.engine import ProactiveEngine  # noqa: E402
from app.services.universal_computer import can_safely_retry, verify_tool_result  # noqa: E402
from app.tools.computer_autonomy import InputControlTool
from app.tools.computer_perception import (
    ComputerPerceptionEngine,
    PerceptionSnapshot,
    StaleContextGuard,
    UIElement,
    compute_snapshot_hash,
    diff_snapshots,
    resolve_target,
)
from app.tools.lifecycle import KillSwitchController
from app.tools.spotify_control import SpotifyController
from app.web.browser_adapter import IsolatedBrowserAdapter
from app.web.research_synthesizer import (
    ResearchSynthesizer,
    build_comparison_table,
    extract_price_candidates,
)


def _sample_snapshot(
    window_title: str = "Blocco note",
    elements: list[UIElement] | None = None,
    ocr_text: str | None = None,
) -> PerceptionSnapshot:
    snap = PerceptionSnapshot(
        snapshot_id="snap-test",
        captured_at="2026-12-29T12:00:00+00:00",
        window_title=window_title,
        process_name="notepad.exe",
        elements=elements
        or [
            UIElement(
                element_id="uia:1",
                name="Salva",
                control_type="Button",
                automation_id="btnSave",
                bounds={"left": 10, "top": 20, "width": 80, "height": 30},
                enabled=True,
                focused=False,
                source="uia",
            ),
            UIElement(
                element_id="uia:2",
                name="Annulla",
                control_type="Button",
                automation_id="btnCancel",
                bounds={"left": 100, "top": 20, "width": 80, "height": 30},
                enabled=True,
                focused=False,
                source="uia",
            ),
        ],
        ocr_text=ocr_text,
    )
    snap.content_hash = compute_snapshot_hash(snap)
    return snap


class TestComputerPerceptionAndSafeInput(unittest.TestCase):
    def test_snapshot_hash_stability_and_diff(self) -> None:
        s1 = _sample_snapshot()
        s2 = _sample_snapshot()
        self.assertEqual(s1.content_hash, s2.content_hash)
        same_diff = diff_snapshots(s1, s2)
        self.assertFalse(same_diff["window_changed"])
        self.assertFalse(same_diff["hash_changed"])

        s3 = _sample_snapshot(
            window_title="Impostazioni",
            elements=[
                UIElement(
                    element_id="uia:9",
                    name="Applica",
                    control_type="Button",
                    automation_id="btnApply",
                    bounds={"left": 50, "top": 60, "width": 90, "height": 30},
                )
            ],
        )
        changed = diff_snapshots(s1, s3)
        self.assertTrue(changed["window_changed"])
        self.assertTrue(changed["hash_changed"])
        self.assertGreaterEqual(len(changed["added_elements"]), 1)

    def test_resolve_target_prefers_uia_over_ocr(self) -> None:
        snap = _sample_snapshot(ocr_text="Salva\nEsci senza salvare")
        target = resolve_target(snap, "Salva", control_type="Button", prefer_uia=True)
        self.assertTrue(target["found"])
        self.assertEqual(target["preferred_method"], "uia_invoke")
        self.assertEqual(target["element"]["source"], "uia")
        self.assertEqual(target["element"]["name"], "Salva")

        ocr_target = resolve_target(snap, "Esci senza salvare", prefer_uia=True)
        self.assertTrue(ocr_target["found"])
        self.assertEqual(ocr_target["preferred_method"], "ocr_visual_hint")
        self.assertEqual(ocr_target["element"]["source"], "ocr")

    def test_stale_context_guard_blocks_mismatch_and_click_loop(self) -> None:
        guard = StaleContextGuard(max_repeated_clicks=2)
        ok, reason = guard.check(
            current_window_title="Chrome",
            current_snapshot_hash="abc",
            expected_window="Notepad",
        )
        self.assertFalse(ok)
        self.assertIn("Finestra attiva cambiata", reason)

        ok_hash, hash_reason = guard.check(
            current_window_title="Notepad",
            current_snapshot_hash="new-hash",
            expected_snapshot_hash="old-hash",
        )
        self.assertFalse(ok_hash)
        self.assertIn("obsoleto", hash_reason)

        # Due clic sono ammessi; il terzo sullo stesso stato e coordinata viene bloccato.
        self.assertTrue(guard.record_click("snap1", 100, 100)[0])
        self.assertTrue(guard.record_click("snap1", 101, 101)[0])
        blocked, loop_reason = guard.record_click("snap1", 100, 100)
        self.assertFalse(blocked)
        self.assertIn("loop di clic", loop_reason)

    def test_input_control_registers_kill_switch_hook_and_windows_honesty(self) -> None:
        from app.tools.base import ToolContext

        ks = KillSwitchController()
        perception = ComputerPerceptionEngine()
        perception.record_snapshot(_sample_snapshot("Notepad"))
        tool = InputControlTool(ks, perception_engine=perception)
        self.assertIn("input_control_release", ks.status()["registered_hooks"])
        ctx = ToolContext(agent_id="system")

        if sys.platform != "win32":
            res = asyncio.run(tool.execute({"action": "copy"}, ctx))
            self.assertFalse(res.ok)
            self.assertEqual(res.status, "unavailable")

        # Validazione shortcut supportati non deve lanciare eccezioni
        bad = asyncio.run(tool.execute({"action": "invalid_action"}, ctx))
        self.assertFalse(bad.ok)


class TestBrowserIntelligenceAndResearch(unittest.TestCase):
    def test_extract_price_candidates_eu_us_gbp(self) -> None:
        text = "Offerta speciale 2.399,99 € oppure $1,999.50 o £849.00 — spedizione inclusa."
        prices = extract_price_candidates(text)
        pairs = {(p["currency"], p["amount"]) for p in prices}
        self.assertIn(("EUR", 2399.99), pairs)
        self.assertIn(("USD", 1999.5), pairs)
        self.assertIn(("GBP", 849.0), pairs)

    def test_compare_real_and_honest_missing_prices(self) -> None:
        class _FakeSearch:
            async def search(self, query: str, *, limit: int = 5, language: str = "it"):
                return {
                    "ok": True,
                    "provider": "fake",
                    "results": [
                        {"title": "Shop A", "url": "https://a.example/p", "snippet": "Prezzo ottimo"},
                        {"title": "Shop B", "url": "https://b.example/p", "snippet": "Scheda tecnica"},
                        {"title": "Shop C", "url": "https://c.example/p", "snippet": "Offerta lampo"},
                    ],
                }

        class _FakeFetch:
            async def fetch(self, url: str, *, use_cache: bool = True):
                if "a.example" in url:
                    return {"ok": True, "title": "Shop A", "text": "Prodotto X a 1.299,00 €"}
                if "b.example" in url:
                    return {"ok": True, "title": "Shop B", "text": "Solo specifiche tecniche"}
                return {"ok": False, "error": "timeout"}

        synth = ResearchSynthesizer(search_provider=_FakeSearch(), fetch_client=_FakeFetch())
        res = asyncio.run(synth.compare("prodotto X", max_sources=3))
        self.assertTrue(res["ok"])
        self.assertTrue(res["tainted"])
        self.assertEqual(res["taint_sources"], ["web"])
        self.assertEqual(res["sources_with_price"], 1)
        self.assertEqual(res["lowest_offer"]["best_price"]["amount"], 1299.0)
        statuses = {r["domain"]: r["status"] for r in res["rows"]}
        self.assertEqual(statuses["a.example"], "verified_with_price")
        self.assertEqual(statuses["b.example"], "verified_no_price")
        self.assertEqual(statuses["c.example"], "fetch_failed")
        table = build_comparison_table(res["rows"])
        self.assertIn("1299.00 EUR", table)
        self.assertIn("Non rilevato", table)

    def test_browser_downloads_detects_in_progress_vs_completed(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            dl_dir = data_dir / "browser_downloads"
            dl_dir.mkdir(parents=True)
            (dl_dir / "report.pdf").write_bytes(b"%PDF-1.4")
            (dl_dir / "setup.exe.crdownload").write_bytes(b"partial")

            adapter = IsolatedBrowserAdapter(data_dir=data_dir)
            downloads = adapter.list_downloads()
            by_name = {d["name"]: d for d in downloads}
            self.assertFalse(by_name["report.pdf"]["in_progress"])
            self.assertTrue(by_name["setup.exe.crdownload"]["in_progress"])
            st = adapter.status()
            self.assertEqual(st["tabs_count"], 0)
            self.assertEqual(st["downloads_count"], 2)


class TestClosedLoopExecutionAndSpotify(unittest.TestCase):
    def test_can_safely_retry_blocks_non_idempotent_and_uncertain(self) -> None:
        ok_ro, _ = can_safely_retry("system.read", status="failed")
        self.assertTrue(ok_ro)

        ok_ni, reason_ni = can_safely_retry("os.input_control", status="failed")
        self.assertFalse(ok_ni)
        self.assertTrue(reason_ni)

        ok_unc, _ = can_safely_retry("system.read", outcome_uncertain=True)
        self.assertFalse(ok_unc)

    def test_verify_tool_result_handles_stale_context(self) -> None:
        status, stage, verified, evidence = verify_tool_result(
            "os.input_control",
            {},
            {"ok": False, "status": "stale_context", "error": "UI cambiata"},
        )
        self.assertFalse(verified)
        self.assertEqual(status, "stale_context")
        self.assertEqual(stage, "result_observed")
        self.assertIn("UI cambiata", evidence)

    def test_verify_upstream_evidence_rejects_stale_and_partial(self) -> None:
        res_stale = verify_upstream_evidence(
            [{"id": "s1", "status": "stale_context", "verification_status": "failed"}]
        )
        self.assertFalse(res_stale["ok"])

        res_partial = verify_upstream_evidence(
            [{"id": "s2", "status": "completed", "verification_status": "partially_completed"}]
        )
        self.assertFalse(res_partial["ok"])

    def test_spotify_now_playing_honest_window_hint_fallback(self) -> None:
        ctrl = SpotifyController(media_reader=lambda: {"available": True, "sessions": []})
        with (
            mock.patch.object(ctrl, "_effective_token", return_value=""),
            mock.patch(
                "app.tools.spotify_control._read_spotify_window_hint_sync",
                return_value={
                    "ok": True,
                    "verified": False,
                    "status": "partially_completed",
                    "source": "spotify_window_hint",
                    "title": "Artist - Song",
                },
            ),
        ):
            res = asyncio.run(ctrl.now_playing())
        self.assertFalse(res["verified"])
        self.assertEqual(res["status"], "partially_completed")
        self.assertEqual(res["source"], "spotify_window_hint")


class TestOperationsV5AndProactiveMonitors(unittest.TestCase):
    def test_schema_v5_migration_from_v4_and_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "operations.db"
            # Crea prima uno store reale, poi simula schema v4 rimuovendo scheduled_items e stage/evidence
            ops1 = OperationsStore(db_path=db_path)
            ops1.close()

            conn = sqlite3.connect(str(db_path))
            conn.execute("DROP TABLE IF EXISTS scheduled_items")
            conn.execute("DELETE FROM schema_migrations WHERE version = 5")
            conn.commit()
            conn.close()

            ops2 = OperationsStore(db_path=db_path)
            try:
                self.assertEqual(OPERATIONS_SCHEMA_VERSION, 5)
                self.assertEqual(ops2.schema_version, 5)
                stats = ops2.stats()
                self.assertIn("scheduled_items", stats)
                self.assertTrue(ops2.integrity_check())
            finally:
                ops2.close()

    def test_unclean_recovery_marks_non_idempotent_needs_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ops = OperationsStore(db_path=Path(tmpdir) / "operations.db")
            try:
                ops.start_session(instance_id="old-inst", app_version="0.5.0", runtime_mode="desktop")
                ops.create_task({"id": "t_ni", "title": "Non-idemp", "goal": "Click", "status": "running"})
                ops.insert_task_step(
                    {
                        "id": "s_ni",
                        "task_id": "t_ni",
                        "seq": 1,
                        "agent_id": "system",
                        "description": "Click rischioso",
                        "status": "running",
                        "idempotent": False,
                    }
                )
                ops.create_task({"id": "t_id", "title": "Idemp", "goal": "Read", "status": "running"})
                ops.insert_task_step(
                    {
                        "id": "s_id",
                        "task_id": "t_id",
                        "seq": 1,
                        "agent_id": "system",
                        "description": "Lettura stato",
                        "status": "running",
                        "idempotent": True,
                    }
                )
                interrupted = ops.mark_unclean_sessions_interrupted(current_instance_id="new-inst")
                self.assertGreaterEqual(interrupted, 1)
                self.assertEqual(ops.get_task("t_ni")["status"], "needs_review")
                self.assertEqual(ops.get_task("t_id")["status"], "paused")
            finally:
                ops.close()

    def test_proactive_timer_and_download_watch_polling(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            dl_dir = data_dir / "browser_downloads"
            dl_dir.mkdir(parents=True)
            ops = OperationsStore(db_path=data_dir / "operations.db")
            try:
                eng = ProactiveEngine(ops_store=ops, enabled=True)
                timer = eng.schedule_timer(title="Controlla pasta", seconds=1, message="È pronta")
                watch = eng.watch_downloads(filename_hint="fattura", title="Attendi fattura")

                # Ancora in corso (.crdownload) → non deve scattare
                partial = dl_dir / "fattura_2026.pdf.crdownload"
                partial.write_bytes(b"part")
                browser = IsolatedBrowserAdapter(data_dir=data_dir)
                fired_early = eng.poll_due_items(
                    browser_adapter=browser,
                    now=datetime.now(timezone.utc) + timedelta(seconds=5),
                )
                # Timer è scaduto, download no
                fired_ids = {f["item"]["id"] for f in fired_early}
                self.assertIn(timer["id"], fired_ids)
                self.assertNotIn(watch["id"], fired_ids)

                # Completamento download → deve scattare ora
                partial.rename(dl_dir / "fattura_2026.pdf")
                fired_late = eng.poll_due_items(
                    browser_adapter=browser,
                    now=datetime.now(timezone.utc) + timedelta(seconds=10),
                )
                fired_late_ids = {f["item"]["id"] for f in fired_late}
                self.assertIn(watch["id"], fired_late_ids)
            finally:
                ops.close()


if __name__ == "__main__":
    unittest.main()
