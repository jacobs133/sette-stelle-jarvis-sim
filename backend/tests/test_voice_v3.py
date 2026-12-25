"""Test automatici del sottosistema vocale locale V3 (senza download né GPU)."""

from __future__ import annotations

import asyncio
import io
import struct
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.voice.base import (
    AudioBuffer,
    AudioFormat,
    SpeechSynthesisRequest,
    SpeechSynthesisResult,
    SpeechToTextProvider,
    TextToSpeechProvider,
    TranscriptionRequest,
    TranscriptionResult,
    VadFrameResult,
    VoiceActivityDetector,
    VoiceComponentHealth,
)
from app.voice.providers.audio_utils import pcm_to_wav_bytes, rms_energy
from app.voice.providers.piper_tts import _validate_voice_name, list_installed_piper_voices
from app.voice.providers.session_manager import LocalVoiceSessionManager
from app.voice.service import VoiceService, apply_persisted_voice_config


class _FakeStt(SpeechToTextProvider):
    def __init__(self, text: str = "Ciao JARVIS") -> None:
        self._text = text
        self.calls = 0

    @property
    def name(self) -> str:
        return "fake_stt"

    @property
    def initialized(self) -> bool:
        return True

    async def initialize(self) -> None:
        return None

    async def check_health(self) -> VoiceComponentHealth:
        return VoiceComponentHealth(
            kind="stt",
            provider=self.name,
            status="ready",
            configured=True,
            initialized=True,
            available=True,
            capabilities=("stt", "local"),
            message="ok",
        )

    async def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
        self.calls += 1
        return TranscriptionResult(
            text=self._text,
            provider=self.name,
            language=request.language or "it",
            duration_ms=12,
        )

    async def aclose(self) -> None:
        return None


class _FakeTts(TextToSpeechProvider):
    def __init__(self) -> None:
        self.cancelled = False

    @property
    def name(self) -> str:
        return "fake_tts"

    @property
    def initialized(self) -> bool:
        return True

    async def initialize(self) -> None:
        return None

    async def check_health(self) -> VoiceComponentHealth:
        return VoiceComponentHealth(
            kind="tts",
            provider=self.name,
            status="ready",
            configured=True,
            initialized=True,
            available=True,
            capabilities=("tts", "local"),
            message="ok",
        )

    async def cancel_active(self) -> None:
        self.cancelled = True

    async def synthesize(self, request: SpeechSynthesisRequest) -> SpeechSynthesisResult:
        samples = struct.pack("<160h", *([1000] * 160))
        return SpeechSynthesisResult(
            audio=AudioBuffer(
                data=samples,
                format=AudioFormat(sample_rate=22050, channels=1, sample_width_bytes=2),
            ),
            provider=self.name,
            voice=request.voice or "it_IT-paola-medium",
            duration_ms=5,
        )

    async def synthesize_stream(self, request: SpeechSynthesisRequest):
        if False:
            yield AudioBuffer(data=b"")

    async def aclose(self) -> None:
        return None


class _FakeVad(VoiceActivityDetector):
    def __init__(self, speech: bool = True, probability: float = 0.9) -> None:
        self._speech = speech
        self._probability = probability

    @property
    def name(self) -> str:
        return "fake_vad"

    @property
    def initialized(self) -> bool:
        return True

    async def initialize(self) -> None:
        return None

    async def check_health(self) -> VoiceComponentHealth:
        return VoiceComponentHealth(
            kind="vad",
            provider=self.name,
            status="ready",
            configured=True,
            initialized=True,
            available=True,
            capabilities=("vad", "local"),
            message="ok",
        )

    async def detect(self, audio: AudioBuffer) -> VadFrameResult:
        return VadFrameResult(is_speech=self._speech, probability=self._probability, provider=self.name)

    async def reset(self) -> None:
        return None

    async def aclose(self) -> None:
        return None


def _settings(tmp_path: Path, *, enabled: bool = True) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=str(tmp_path),
        voice_enabled=enabled,
        voice_stt_provider="faster_whisper",
        voice_tts_provider="piper",
        voice_vad_provider="silero_vad",
    )


def test_pcm_to_wav_and_rms_helpers() -> None:
    pcm = struct.pack("<320h", *([8192] * 320))
    wav_bytes = pcm_to_wav_bytes(AudioBuffer(data=pcm, format=AudioFormat(sample_rate=16000)))
    with wave.open(io.BytesIO(wav_bytes), "rb") as reader:
        assert reader.getframerate() == 16000
        assert reader.getnchannels() == 1
        assert reader.getnframes() == 320
    assert rms_energy(pcm) == pytest.approx(8192 / 32768.0, rel=1e-3)


def test_piper_voice_validation_blocks_path_traversal(tmp_path: Path) -> None:
    with pytest.raises(Exception):
        _validate_voice_name("../secret")
    with pytest.raises(Exception):
        _validate_voice_name("a/b")
    assert _validate_voice_name("it_IT-paola-medium.onnx") == "it_IT-paola-medium"

    (tmp_path / "it_IT-paola-medium.onnx").write_bytes(b"onnx")
    (tmp_path / "it_IT-paola-medium.onnx.json").write_text("{}", encoding="utf-8")
    (tmp_path / "incomplete.onnx").write_bytes(b"onnx")
    assert list_installed_piper_voices(tmp_path) == ["it_IT-paola-medium"]


def test_session_manager_cancels_previous_turn() -> None:
    async def _run() -> None:
        mgr = LocalVoiceSessionManager()
        t1 = await mgr.begin_turn(turn_id="turn-1")
        assert not t1.cancelled
        t2 = await mgr.begin_turn(turn_id="turn-2")
        assert t1.cancelled
        assert mgr.is_turn_cancelled("turn-1")
        assert not t2.cancelled
        await mgr.cancel_turn("turn-2")
        assert t2.cancelled
        # Un turno già cancellato non deve ripartire.
        t1_again = await mgr.begin_turn(turn_id="turn-1")
        assert t1_again.cancelled

    asyncio.run(_run())


def test_voice_endpoints_end_to_end_with_fakes(tmp_path: Path) -> None:
    settings = _settings(tmp_path, enabled=True)
    stt = _FakeStt("Dimmi che ore sono")
    tts = _FakeTts()
    vad = _FakeVad(speech=True, probability=0.88)
    mgr = LocalVoiceSessionManager()
    service = VoiceService(
        settings=settings,
        stt_provider=stt,
        tts_provider=tts,
        vad_provider=vad,
        session_manager=mgr,
    )
    app = create_app(settings=settings, voice_service=service)
    client = TestClient(app)

    pcm = struct.pack("<1600h", *([4000] * 1600))
    resp = client.post(
        "/api/v1/voice/transcribe?sample_rate=16000&channels=1&language=it&turn_id=t1",
        content=pcm,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["text"] == "Dimmi che ore sono"
    assert body["speech_detected"] is True
    assert stt.calls == 1

    speak = client.post(
        "/api/v1/voice/speak",
        json={"text": "Sono le quattordici.", "turn_id": "t1"},
    )
    assert speak.status_code == 200
    assert speak.headers["content-type"].startswith("audio/wav")
    assert speak.content[:4] == b"RIFF"

    inter = client.post("/api/v1/voice/interrupt", json={"turn_id": "t1"})
    assert inter.status_code == 200
    assert inter.json()["interrupted"] is True
    assert tts.cancelled is True

    speak_stale = client.post(
        "/api/v1/voice/speak",
        json={"text": "Risposta obsoleta.", "turn_id": "t1"},
    )
    assert speak_stale.status_code == 409


def test_vad_skips_whisper_on_silence(tmp_path: Path) -> None:
    settings = _settings(tmp_path, enabled=True)
    stt = _FakeStt("Non deve essere chiamato")
    vad = _FakeVad(speech=False, probability=0.05)
    service = VoiceService(
        settings=settings,
        stt_provider=stt,
        tts_provider=_FakeTts(),
        vad_provider=vad,
        session_manager=LocalVoiceSessionManager(),
    )
    pcm = struct.pack("<1600h", *([0] * 1600))
    res = asyncio.run(service.transcribe_pcm(pcm_bytes=pcm, sample_rate=16000, channels=1))
    assert res.speech_detected is False
    assert res.text == ""
    assert stt.calls == 0


def test_voice_config_persists_to_data_dir(tmp_path: Path) -> None:
    settings = _settings(tmp_path, enabled=False)
    service = VoiceService(settings=settings)
    app = create_app(settings=settings, voice_service=service)
    client = TestClient(app)

    update = client.post(
        "/api/v1/voice/config",
        json={"enabled": True, "stt_model": "base", "tts_voice": "it_IT-riccardo-x_low"},
    )
    assert update.status_code == 200
    data = update.json()
    assert data["enabled"] is True
    assert data["stt_model"] == "base"
    assert data["tts_voice"] == "it_IT-riccardo-x_low"
    assert data["persisted"] is True

    reloaded = apply_persisted_voice_config(_settings(tmp_path, enabled=False))
    assert reloaded.voice_enabled is True
    assert reloaded.voice_stt_model == "base"
    assert reloaded.voice_tts_voice == "it_IT-riccardo-x_low"
