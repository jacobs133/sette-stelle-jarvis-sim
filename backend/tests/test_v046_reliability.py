"""Test suite JARVIS v0.4.6 — Universal Execution Reliability, Real Search,
Windows Path Resolution, Verified Spotify Control & Wake Word Reliability.
"""

from __future__ import annotations

import array
import asyncio
import math
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from app.security.path_guard import PathGuard
from app.services.chat import DEFAULT_SYSTEM_PROMPT
from app.services.chat_actions import ChatActionContext, _resolve_friendly_root
from app.services.universal_computer import ExecutionOutcome, verify_tool_result
from app.settings_store import AppSettingsStore
from app.tools.spotify_control import SpotifyController, score_track_match
from app.tools.windows_paths import (
    friendly_path_error,
    normalize_folder_alias,
    resolve_known_folder,
    resolve_path_or_alias,
)
from app.voice.providers.wakeword import LocalWakeWordEngine, _preprocess_pcm_s16le
from app.web.search_provider import SearXNGSearchProvider


def _make_pcm_s16le(samples: list[int]) -> bytes:
    arr = array.array("h", [max(-32768, min(32767, int(s))) for s in samples])
    return arr.tobytes()


def _make_sine_pcm(
    amplitude: int,
    *,
    num_samples: int = 2560,
    dc_offset: int = 0,
    freq_hz: float = 440.0,
    sample_rate: int = 16000,
) -> bytes:
    out: list[int] = []
    for i in range(num_samples):
        val = dc_offset + amplitude * math.sin(2.0 * math.pi * freq_hz * i / sample_rate)
        out.append(int(round(val)))
    return _make_pcm_s16le(out)


class _FakeOwwModel:
    """Stub openWakeWord deterministico per testare multi-frame, spike e secondary verifier."""

    def __init__(self, scores: list[float]) -> None:
        self._scores = list(scores)
        self._idx = 0
        self.models = {"hey_jarvis": object()}
        self.resets = 0

    def predict(self, _frame: object) -> dict[str, float]:
        if self._idx < len(self._scores):
            val = self._scores[self._idx]
            self._idx += 1
        else:
            val = self._scores[-1] if self._scores else 0.0
        return {"hey_jarvis": val}

    def reset(self) -> None:
        self.resets += 1


class _FakeNumpy:
    int16 = "int16"

    @staticmethod
    def asarray(arr: object, dtype: object = None) -> list[int]:
        return list(arr)  # type: ignore[arg-type]


class _FakeOwwModule(types.ModuleType):
    pass


class TestExecutionVerificationV046(unittest.TestCase):
    def test_verify_tool_result_web_search_never_completes_on_zero_results(self) -> None:
        status, stage, verified, evidence = verify_tool_result(
            "web.search",
            {"query": "meteo roma"},
            {"ok": True, "count": 0, "results": []},
        )
        self.assertEqual(status, "failed")
        self.assertEqual(stage, "result_observed")
        self.assertFalse(verified)
        self.assertTrue(evidence)

        status_ok, stage_ok, verified_ok, _ = verify_tool_result(
            "web.search",
            {"query": "python"},
            {"ok": True, "count": 1, "results": [{"title": "Python", "url": "https://python.org"}]},
        )
        self.assertEqual(status_ok, "succeeded")
        self.assertEqual(stage_ok, "task_verified")
        self.assertTrue(verified_ok)

    def test_verify_tool_result_spotify_partial_and_unavailable(self) -> None:
        st_part, stage_part, ver_part, _ = verify_tool_result(
            "os.app_action",
            {"app": "spotify", "action": "play"},
            {
                "ok": False,
                "verified": False,
                "status": "partially_completed",
                "warning": "Spotify aperto ma brano non confermato.",
            },
        )
        self.assertEqual(st_part, "partially_completed")
        self.assertEqual(stage_part, "action_executed")
        self.assertFalse(ver_part)

        st_unavail, _, ver_unavail, _ = verify_tool_result(
            "os.app_action",
            {"app": "spotify", "action": "now_playing"},
            {"ok": False, "verified": False, "status": "unavailable", "error": "No media session"},
        )
        self.assertEqual(st_unavail, "unavailable")
        self.assertFalse(ver_unavail)

    def test_canonical_status_and_anti_hallucination_prompt(self) -> None:
        ctx_ok = ChatActionContext()
        ctx_ok.outcomes.append(
            ExecutionOutcome(
                tool="fs.read",
                args={"path": "note.txt"},
                status="succeeded",
                summary="File letto.",
                stage="task_verified",
                verified=True,
                evidence="bytes=42",
            )
        )
        self.assertEqual(ctx_ok.overall_status, "succeeded")
        self.assertEqual(ctx_ok.canonical_status, "completed")

        ctx_unverified = ChatActionContext()
        ctx_unverified.outcomes.append(
            ExecutionOutcome(
                tool="os.app_action",
                args={"app": "spotify", "action": "play"},
                status="partially_completed",
                summary="Spotify aperto sulla ricerca, brano non confermato.",
                stage="action_executed",
                verified=False,
            )
        )
        self.assertEqual(ctx_unverified.overall_status, "partial")
        self.assertEqual(ctx_unverified.canonical_status, "partially_completed")
        prompt_text = ctx_unverified.format_for_prompt()
        self.assertIn("non", prompt_text.lower())

        # Il prompt di sistema principale istruisce esplicitamente a nascondere il gergo interno
        self.assertIn("senza esporre dettagli interni", DEFAULT_SYSTEM_PROMPT)


class TestMultiProviderSearchV046(unittest.IsolatedAsyncioTestCase):
    async def test_fallback_chain_ddg_html_to_lite_and_tainted(self) -> None:
        provider = SearXNGSearchProvider(allow_direct_fallback=True)
        with (
            mock.patch.object(
                provider,
                "_search_duckduckgo_html",
                new=mock.AsyncMock(
                    return_value={
                        "ok": False,
                        "provider": "duckduckgo_https",
                        "status": "no_results",
                        "error": "CAPTCHA",
                        "results": [],
                    }
                ),
            ),
            mock.patch.object(
                provider,
                "_search_duckduckgo_lite",
                new=mock.AsyncMock(
                    return_value={
                        "ok": True,
                        "provider": "duckduckgo_lite",
                        "results": [
                            {
                                "title": "Risultato reale Lite",
                                "url": "https://example.org/info",
                                "snippet": "Contenuto verificato",
                                "engine": "duckduckgo_lite",
                            }
                        ],
                    }
                ),
            ),
        ):
            res = await provider.search("notizia reale")

        self.assertTrue(res["ok"])
        self.assertTrue(res["verified"])
        self.assertEqual(res["provider"], "duckduckgo_lite")
        self.assertEqual(res["count"], 1)
        self.assertTrue(res["tainted"])
        self.assertIn("web", res["taint_sources"])
        self.assertEqual(len(res["attempts"]), 2)

    async def test_fallback_to_wikipedia_when_ddg_fails(self) -> None:
        provider = SearXNGSearchProvider(allow_direct_fallback=True)
        with (
            mock.patch.object(
                provider,
                "_search_duckduckgo_html",
                new=mock.AsyncMock(return_value={"ok": False, "status": "unavailable", "error": "timeout", "results": []}),
            ),
            mock.patch.object(
                provider,
                "_search_duckduckgo_lite",
                new=mock.AsyncMock(return_value={"ok": False, "status": "no_results", "error": "empty", "results": []}),
            ),
            mock.patch.object(
                provider,
                "_search_wikipedia_api",
                new=mock.AsyncMock(
                    return_value={
                        "ok": True,
                        "provider": "wikipedia_it",
                        "results": [
                            {
                                "title": "Roma",
                                "url": "https://it.wikipedia.org/wiki/Roma",
                                "snippet": "Capitale d'Italia.",
                                "engine": "wikipedia_it",
                            }
                        ],
                    }
                ),
            ),
        ):
            res = await provider.search("Roma")

        self.assertTrue(res["ok"])
        self.assertTrue(res["verified"])
        self.assertEqual(res["provider"], "wikipedia_it")
        self.assertEqual(res["status"], "completed")

    async def test_zero_results_never_returns_ok_true(self) -> None:
        provider = SearXNGSearchProvider(allow_direct_fallback=True)
        with (
            mock.patch.object(
                provider,
                "_search_duckduckgo_html",
                new=mock.AsyncMock(return_value={"ok": False, "status": "no_results", "error": "empty", "results": []}),
            ),
            mock.patch.object(
                provider,
                "_search_duckduckgo_lite",
                new=mock.AsyncMock(return_value={"ok": False, "status": "no_results", "error": "empty", "results": []}),
            ),
            mock.patch.object(
                provider,
                "_search_wikipedia_api",
                new=mock.AsyncMock(return_value={"ok": False, "status": "no_results", "error": "empty", "results": []}),
            ),
        ):
            res = await provider.search("xyzzyqwkjl999")

        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])
        self.assertEqual(res["count"], 0)
        self.assertEqual(res["status"], "no_results")
        self.assertTrue(res["tainted"])


class TestWindowsPathsAndGuardV046(unittest.TestCase):
    def test_alias_resolution_and_subpaths_respect_path_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            downloads = root / "Downloads"
            downloads.mkdir()
            sample = downloads / "appunti.txt"
            sample.write_text("ciao", encoding="utf-8")

            guard = PathGuard(allowed_roots=[str(downloads)])
            def _fake_known(alias: str, *, must_exist: bool = False):
                return downloads if alias.strip().lower() in {"download", "downloads", "scaricati"} else None
            with mock.patch("app.tools.windows_paths.resolve_known_folder", side_effect=_fake_known):
                resolved_dir = resolve_path_or_alias("Download", guard)
                resolved_file = resolve_path_or_alias("Downloads/appunti.txt", guard)
                self.assertEqual(Path(resolved_dir), downloads)
                self.assertEqual(Path(resolved_file), sample)
                # La validazione PathGuard passa correttamente sul percorso canonico risolto
                ok_res = guard.validate(resolved_file, must_exist=True)
                self.assertTrue(ok_res.allowed)
                self.assertEqual(ok_res.canonical_path, str(sample.resolve()))

                # Non bypassa mai la sicurezza per file fuori dalle radici consentite
                bad_res = guard.validate("/etc/passwd")
                self.assertFalse(bad_res.allowed)
                msg = friendly_path_error(bad_res.violation_code, "/etc/passwd")
                self.assertNotIn("Path Guard", msg)
                self.assertNotIn("denylist", msg.lower())

    def test_normalize_and_friendly_errors_no_jargon(self) -> None:
        self.assertEqual(normalize_folder_alias("cartella Download"), "downloads")
        self.assertEqual(normalize_folder_alias("Scrivania"), "desktop")
        self.assertEqual(normalize_folder_alias("Documenti"), "documents")

        for code in ("relative_path_blocked", "outside_allowed_roots", "no_allowed_roots", "denylist_blocked", "not_found"):
            text = friendly_path_error(code, "Downloads")
            self.assertNotIn("Path Guard", text)
            self.assertNotIn("relative_path_blocked", text)
            self.assertTrue(len(text) > 15)

    def test_chat_actions_resolve_friendly_root(self) -> None:
        ca_mod = sys.modules[_resolve_friendly_root.__module__]
        with tempfile.TemporaryDirectory() as tmp:
            downloads = Path(tmp) / "Downloads"
            downloads.mkdir()
            with mock.patch.dict(_resolve_friendly_root.__globals__, {"resolve_known_folder": lambda *_a, **_kw: downloads}):
                resolved = ca_mod._resolve_friendly_root("download", [str(downloads)]) if ca_mod._resolve_friendly_root is _resolve_friendly_root else _resolve_friendly_root("download", [str(downloads)])
                self.assertEqual(resolved, str(downloads))
                self.assertIsNone(_resolve_friendly_root("download", []))
        self.assertIsNotNone(resolve_known_folder("downloads", must_exist=False))


class TestSpotifyControlV046(unittest.IsolatedAsyncioTestCase):
    def test_score_track_match(self) -> None:
        self.assertGreaterEqual(score_track_match("Blinding Lights", "Blinding Lights", "The Weeknd"), 0.99)
        self.assertGreaterEqual(score_track_match("metti viva la vida su spotify", "Viva La Vida", "Coldplay"), 0.99)
        self.assertLess(score_track_match("Bohemian Rhapsody", "Shape of You", "Ed Sheeran"), 0.2)

    async def test_now_playing_and_control_verified_via_media_session(self) -> None:
        state = {"status": "Paused", "title": "Time", "artist": "Hans Zimmer"}

        def fake_reader() -> dict[str, object]:
            return {
                "available": True,
                "sessions": [
                    {
                        "app_id": "Spotify.exe",
                        "title": state["title"],
                        "artist": state["artist"],
                        "album": "Inception",
                        "playback_status": state["status"],
                    }
                ],
            }

        def fake_controller(action: str, *, spotify_only: bool = False) -> dict[str, object]:
            self.assertTrue(spotify_only)
            if action in {"play", "resume"}:
                state["status"] = "Playing"
                return {"ok": True, "status": "executed"}
            if action == "pause":
                state["status"] = "Paused"
                return {"ok": True, "status": "executed"}
            return {"ok": False, "status": "unavailable"}

        ctrl = SpotifyController(
            access_token="",
            media_reader=fake_reader,
            media_controller=fake_controller,
        )
        with mock.patch("app.tools.spotify_control.asyncio.sleep", new=mock.AsyncMock()):
            np = await ctrl.now_playing()
            self.assertTrue(np["ok"])
            self.assertTrue(np["verified"])
            self.assertFalse(np["is_playing"])

            played = await ctrl.control_playback("resume")
            self.assertTrue(played["ok"])
            self.assertTrue(played["verified"])
            self.assertEqual(played["status"], "completed")

            paused = await ctrl.control_playback("pause")
            self.assertTrue(paused["ok"])
            self.assertTrue(paused["verified"])
            self.assertEqual(paused["status"], "completed")

    async def test_search_and_play_refuses_false_success_when_unverified(self) -> None:
        ctrl = SpotifyController(
            access_token="",
            media_reader=lambda: {"available": True, "sessions": []},
            media_controller=lambda *_a, **_kw: {"ok": False, "status": "unavailable"},
        )
        ticks = iter([0.0, 0.5, 3.0, 4.0])
        fake_time = types.SimpleNamespace(monotonic=lambda: next(ticks, 10.0))
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch("os.startfile", create=True),
            mock.patch("app.tools.spotify_control.time", fake_time),
            mock.patch("app.tools.spotify_control.asyncio.sleep", new=mock.AsyncMock()),
        ):
            res = await ctrl.search_and_play("Imagine Dragons Believer", auto_play=True)
        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])
        self.assertEqual(res["status"], "partially_completed")

    async def test_non_windows_reports_unavailable_honestly(self) -> None:
        ctrl = SpotifyController(access_token="")
        with mock.patch.object(sys, "platform", "linux"):
            res = await ctrl.search_and_play("Daft Punk", auto_play=True)
        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])
        self.assertEqual(res["status"], "unavailable")


class TestWakeWordReliabilityV046(unittest.TestCase):
    def test_preprocess_removes_dc_offset_and_does_not_amplify_silence(self) -> None:
        silent_with_dc = _make_sine_pcm(10, num_samples=1600, dc_offset=2000)
        processed, rms, _peak, _snr = _preprocess_pcm_s16le(silent_with_dc, noise_floor_rms=0.008)
        mean_after = sum(processed) / len(processed)
        self.assertLess(abs(mean_after), 2.0)
        self.assertLess(rms, 0.002)

        # Un parlato debole sopra la soglia viene leggermente normalizzato
        quiet_speech = _make_sine_pcm(1200, num_samples=1600, dc_offset=0)
        proc_speech, rms_speech, _, snr_speech = _preprocess_pcm_s16le(quiet_speech, noise_floor_rms=0.008)
        rms_after = math.sqrt(sum(s * s for s in proc_speech) / len(proc_speech)) / 32768.0
        self.assertGreater(rms_after, rms_speech)
        self.assertGreater(snr_speech, 5.0)

    def test_calibration_and_reset(self) -> None:
        engine = LocalWakeWordEngine(threshold=0.35, confirmation_frames=2)
        noise_pcm = _make_sine_pcm(900, num_samples=3200)
        cal = engine.calibrate_noise(noise_pcm)
        self.assertTrue(cal["ok"])
        self.assertEqual(cal["status"], "calibrated")
        self.assertGreater(engine.noise_floor_rms, 0.01)
        self.assertEqual(engine.status()["calibration_samples"], 1)

        reset = engine.calibrate_noise(reset=True)
        self.assertTrue(reset["ok"])
        self.assertEqual(reset["status"], "reset")
        self.assertAlmostEqual(engine.noise_floor_rms, 0.008, places=4)
        self.assertEqual(engine.status()["calibration_samples"], 0)

    def test_multiframe_confirmation_and_high_confidence_spike(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mdir = Path(tmp)
            (mdir / "hey_jarvis.onnx").write_bytes(b"fake-onnx")
            (mdir / "melspectrogram.onnx").write_bytes(b"fake-mel")
            (mdir / "embedding_model.onnx").write_bytes(b"fake-emb")

            engine = LocalWakeWordEngine(
                models_dir=mdir,
                threshold=0.35,
                cooldown_seconds=0.5,
                confirmation_frames=2,
            )
            fake_model = _FakeOwwModel([0.42, 0.10, 0.42, 0.44])
            engine._model = fake_model
            engine._model_loaded_path = str(mdir / "hey_jarvis.onnx")
            engine._model_labels = ("hey_jarvis",)

            chunk = _make_sine_pcm(4000, num_samples=1280)
            with (
                mock.patch.object(engine, "package_installed", return_value=True),
                mock.patch.dict(sys.modules, {"numpy": _FakeNumpy}),
            ):
                # Singolo picco sopra soglia ma sotto spike: NON scatta ancora
                d1 = engine.detect_pcm(chunk)
                self.assertFalse(d1.detected)
                self.assertEqual(d1.consecutive_hits, 1)
                # Frame basso azzera il contatore
                d2 = engine.detect_pcm(chunk)
                self.assertFalse(d2.detected)
                self.assertEqual(d2.consecutive_hits, 0)
                # Due frame consecutivi sopra soglia: SCATTA
                d3 = engine.detect_pcm(chunk)
                self.assertFalse(d3.detected)
                d4 = engine.detect_pcm(chunk)
                self.assertTrue(d4.detected)
                self.assertEqual(d4.verified_by, "onnx_multiframe")

            # Verifica spike ad alta confidenza (>= threshold + 0.22)
            engine2 = LocalWakeWordEngine(
                models_dir=mdir,
                threshold=0.35,
                confirmation_frames=3,
            )
            engine2._model = _FakeOwwModel([0.70])
            engine2._model_loaded_path = str(mdir / "hey_jarvis.onnx")
            with (
                mock.patch.object(engine2, "package_installed", return_value=True),
                mock.patch.dict(sys.modules, {"numpy": _FakeNumpy}),
            ):
                ds = engine2.detect_pcm(chunk)
                self.assertTrue(ds.detected)
                self.assertEqual(ds.verified_by, "onnx_spike")

    def test_honest_model_target_and_secondary_verifier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mdir = Path(tmp)
            hey = mdir / "hey_jarvis.onnx"
            hey.write_bytes(b"fake-hey")
            (mdir / "melspectrogram.onnx").write_bytes(b"fake-mel")
            (mdir / "embedding_model.onnx").write_bytes(b"fake-emb")

            engine = LocalWakeWordEngine(models_dir=mdir, threshold=0.35, confirmation_frames=2)
            with mock.patch.object(engine, "package_installed", return_value=True):
                st = engine.status()
                self.assertEqual(st["model_target"], "hey_jarvis")
                self.assertFalse(st["matches_standalone_jarvis"])

            # Modello personalizzato standalone jarvis.onnx
            custom = mdir / "jarvis.onnx"
            custom.write_bytes(b"fake-custom")
            with mock.patch.object(engine, "package_installed", return_value=True):
                st_custom = engine.status()
                self.assertEqual(st_custom["model_target"], "jarvis_custom")
                self.assertTrue(st_custom["matches_standalone_jarvis"])

            # Hook secondario offline su punteggio borderline
            engine._model = _FakeOwwModel([0.24])  # >= 0.35 * 0.55 = 0.1925
            engine._model_loaded_path = str(custom)
            engine.set_secondary_verifier(lambda _pcm, _sr: "Ehi Jarvis, che ore sono")
            big_chunk = _make_sine_pcm(4000, num_samples=1280 * 4)
            with (
                mock.patch.object(engine, "package_installed", return_value=True),
                mock.patch.dict(sys.modules, {"numpy": _FakeNumpy}),
            ):
                d_sec = engine.detect_pcm(big_chunk)
                self.assertTrue(d_sec.detected)
                self.assertEqual(d_sec.verified_by, "secondary_stt")


class TestSettingsPersistenceV046(unittest.TestCase):
    def test_wake_word_confirmation_and_noise_floor_persist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "app_settings.json"
            store = AppSettingsStore(path)
            saved = store.save(
                {
                    "wake_word_confirmation_frames": 3,
                    "wake_word_noise_floor": 0.024,
                }
            )
            self.assertEqual(saved["wake_word_confirmation_frames"], 3)
            self.assertAlmostEqual(float(saved["wake_word_noise_floor"]), 0.024, places=4)

            reloaded = AppSettingsStore(path).load()
            self.assertEqual(reloaded["wake_word_confirmation_frames"], 3)
            self.assertAlmostEqual(float(reloaded["wake_word_noise_floor"]), 0.024, places=4)

            # Clamping di sicurezza
            clamped = store.save(
                {
                    "wake_word_confirmation_frames": 99,
                    "wake_word_noise_floor": 5.0,
                }
            )
            self.assertEqual(clamped["wake_word_confirmation_frames"], 5)
            self.assertAlmostEqual(float(clamped["wake_word_noise_floor"]), 0.25, places=4)


if __name__ == "__main__":
    unittest.main()
