"""Test suite per JARVIS v0.4.0 F6: 3 modalità vocali, Wake Word «Jarvis», turni continui senza ripetizione & ProactiveEngine."""

from __future__ import annotations

import tempfile
from pathlib import Path

from app.events.bus import EventBus
from app.ops_store.repository import OperationsStore
from app.proactive.engine import ProactiveEngine
from app.voice.providers.turn_manager import VoiceTurnManager
from app.voice.providers.wakeword import LocalWakeWordEngine


def test_three_voice_modes_and_continuous_turn_without_repeating_wake_word() -> None:
    tm = VoiceTurnManager(mode="push_to_talk", voice_enabled=True, mic_enabled=True, wake_word_enabled=False, follow_up_window_s=20.0)
    snap = tm.snapshot()
    assert snap["mode"] == "push_to_talk" and snap["ptt_always_available"] is True

    # Passaggio a wake_word
    snap = tm.configure(mode="wake_word", wake_word_enabled=True)
    assert snap["mode"] == "wake_word" and snap["state"] == "wake_listening"
    assert tm.requires_wake_word_now() is True

    # Rilevata «Jarvis» -> entra in ascolto attivo
    snap = tm.on_wake_word_detected()
    assert snap["state"] == "active_listening"
    assert tm.requires_wake_word_now() is False

    # Primo turno finito e risposta terminata -> rimane attivo nella finestra senza ripetere «Jarvis»
    tm.handle_event("speech_end")
    tm.handle_event("start_speaking")
    snap = tm.handle_event("finish_speaking")
    assert snap["state"] == "active_listening"
    assert tm.requires_wake_word_now() is False
    assert snap["follow_up_remaining_s"] > 0

    # Push-to-Talk resta sempre disponibile anche in modalità wake_word
    snap = tm.handle_event("ptt_start")
    assert snap["state"] == "active_listening" and snap["last_trigger"] == "push_to_talk"

    # Passaggio immediato a modalità continuous
    snap = tm.configure(mode="continuous")
    assert snap["mode"] == "continuous" and snap["state"] == "active_listening"
    assert tm.requires_wake_word_now() is False

    # Privacy / microfono disattivato -> muted immediato
    snap = tm.configure(mic_enabled=False)
    assert snap["state"] == "muted" and snap["ptt_always_available"] is False


def test_wake_word_engine_honest_cpu_status() -> None:
    ww = LocalWakeWordEngine(models_dir=Path("/nonexistent/models"))
    st = ww.status()
    assert st["device"] == "cpu"
    assert st["display_keyword"] == "Jarvis"
    if not st["available"]:
        assert len(st["reason"]) > 0

    with tempfile.TemporaryDirectory() as d:
        mdir = Path(d)
        (mdir / "hey_jarvis_v0.1.onnx").write_bytes(b"fake")
        (mdir / "melspectrogram.onnx").write_bytes(b"fake")
        (mdir / "embedding_model.onnx").write_bytes(b"fake")
        ww2 = LocalWakeWordEngine(models_dir=mdir)
        found = ww2.find_local_model()
        assert found is not None and found.name == "hey_jarvis_v0.1.onnx"
        backbones = ww2._find_backbone_paths()
        assert "melspec_model_path" in backbones and "embedding_model_path" in backbones


def test_proactive_engine_persistence_and_disable() -> None:
    with tempfile.TemporaryDirectory() as d:
        ops = OperationsStore(data_dir=Path(d) / "data")
        bus = EventBus()
        pe = ProactiveEngine(ops_store=ops, event_bus=bus, enabled=True)
        try:
            ev = pe.emit(category="reminder", title="Backup", message="Verifica backup locale", reason="Test")
            assert ev is not None and pe.unread_count() == 1
            pe.mark_status(ev["id"], "read")
            assert pe.unread_count() == 0

            pe.set_enabled(False)
            assert pe.emit(category="reminder", title="Ignora", message="Off", reason="Off") is None
            # Gli avvisi di sicurezza/approvazione restano comunque notificati
            sec = pe.emit(category="approval", title="Conferma", message="Azione HIGH", reason="Sicurezza")
            assert sec is not None
        finally:
            ops.close()
