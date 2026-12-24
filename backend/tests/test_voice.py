"""Test automatici per l'infrastruttura vocale V2 (registry, config, DI, health, cleanup)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.errors import FeatureNotImplementedError, VoiceProviderNotFoundError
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
    VoiceMode,
    VoiceSessionInfo,
    VoiceSessionManager,
)
from app.voice.disabled import (
    DisabledSpeechToTextProvider,
    DisabledTextToSpeechProvider,
    DisabledVoiceActivityDetector,
    DisabledVoiceSessionManager,
)
from app.voice.registry import VoiceRegistry, build_default_voice_registry
from app.voice.service import VoiceService
from tests.conftest import StubModelProvider


class _FakeSTT(SpeechToTextProvider):
    def __init__(self, name: str = "fake_stt", *, fail_health: bool = False) -> None:
        self._name = name
        self._fail_health = fail_health
        self.initialized_flag = True
        self.closed = False

    @property
    def name(self) -> str:
        return self._name

    @property
    def initialized(self) -> bool:
        return self.initialized_flag

    async def initialize(self) -> None:
        self.initialized_flag = True

    async def check_health(self) -> VoiceComponentHealth:
        if self._fail_health:
            raise RuntimeError("errore health interno")
        return VoiceComponentHealth(
            kind="stt",
            provider=self._name,
            status="ready",
            configured=True,
            initialized=True,
            available=True,
            capabilities=("transcribe",),
            message="STT di test pronto.",
        )

    async def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
        return TranscriptionResult(text="ciao", provider=self._name, language=request.language)

    async def aclose(self) -> None:
        self.closed = True


class _FakeTTS(TextToSpeechProvider):
    def __init__(self, name: str = "fake_tts", *, fail_close: bool = False) -> None:
        self._name = name
        self._fail_close = fail_close
        self.closed = False

    @property
    def name(self) -> str:
        return self._name

    @property
    def initialized(self) -> bool:
        return True

    async def initialize(self) -> None:
        return None

    async def check_health(self) -> VoiceComponentHealth:
        return VoiceComponentHealth(
            kind="tts",
            provider=self._name,
            status="ready",
            configured=True,
            initialized=True,
            available=True,
            capabilities=("synthesize",),
            message="TTS di test pronto.",
        )

    async def synthesize(self, request: SpeechSynthesisRequest) -> SpeechSynthesisResult:
        return SpeechSynthesisResult(audio=AudioBuffer(data=b"\x00\x00"), provider=self._name)

    def synthesize_stream(self, request: SpeechSynthesisRequest) -> AsyncIterator[AudioBuffer]:
        async def _gen() -> AsyncIterator[AudioBuffer]:
            yield AudioBuffer(data=b"\x00\x00")

        return _gen()

    async def aclose(self) -> None:
        self.closed = True
        if self._fail_close:
            raise RuntimeError("errore chiusura TTS")


class _FakeVAD(VoiceActivityDetector):
    def __init__(self, name: str = "fake_vad") -> None:
        self._name = name
        self.closed = False

    @property
    def name(self) -> str:
        return self._name

    @property
    def initialized(self) -> bool:
        return True

    async def initialize(self) -> None:
        return None

    async def check_health(self) -> VoiceComponentHealth:
        return VoiceComponentHealth(
            kind="vad",
            provider=self._name,
            status="ready",
            configured=True,
            initialized=True,
            available=True,
            capabilities=("detect",),
            message="VAD di test pronto.",
        )

    async def detect(self, audio: AudioBuffer) -> VadFrameResult:
        return VadFrameResult(is_speech=True, probability=0.95, provider=self._name)

    async def reset(self) -> None:
        return None

    async def aclose(self) -> None:
        self.closed = True


class _FakeSessionManager(VoiceSessionManager):
    def __init__(self) -> None:
        self.closed = False

    @property
    def active_session(self) -> VoiceSessionInfo | None:
        return None

    async def start_session(
        self,
        *,
        mode: VoiceMode,
        conversation_id: str | None = None,
    ) -> VoiceSessionInfo:
        return VoiceSessionInfo(
            session_id="sess-1",
            mode=mode,
            conversation_id=conversation_id,
            started_at=datetime.now(timezone.utc),
        )

    async def stop_session(self, session_id: str) -> None:
        return None

    async def aclose(self) -> None:
        self.closed = True


def _make_settings(**overrides: object) -> Settings:
    """Crea Settings isolati ignorando un eventuale backend/.env locale."""
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def test_audio_buffer_duration_calculation() -> None:
    fmt = AudioFormat(sample_rate=16000, channels=1, sample_width_bytes=2)
    buf = AudioBuffer(data=b"\x00" * 32000, format=fmt)
    assert buf.duration_seconds == pytest.approx(1.0)


def test_registry_is_isolated_and_supports_registration() -> None:
    r1 = build_default_voice_registry()
    r2 = build_default_voice_registry()
    r1.register_stt("  Fake_STT  ", lambda _s: _FakeSTT())

    assert "fake_stt" in r1.list_stt_providers()
    assert "fake_stt" not in r2.list_stt_providers()
    assert isinstance(r1.create_stt("FAKE_STT", _make_settings()), _FakeSTT)
    assert r1.list_tts_providers() == ["disabled"]
    assert r1.list_vad_providers() == ["disabled"]


def test_registry_raises_on_missing_or_invalid_provider() -> None:
    registry = VoiceRegistry()
    with pytest.raises(VoiceProviderNotFoundError) as exc:
        registry.create_stt("inesistente", _make_settings())
    assert exc.value.code == "voice_stt_provider_missing"

    with pytest.raises(ValueError):
        registry.register_tts("   ", lambda _s: _FakeTTS())
    with pytest.raises(ValueError):
        registry.register_stt("../bad", lambda _s: _FakeSTT())


async def test_disabled_providers_never_simulate_operations() -> None:
    audio = AudioBuffer(data=b"\x00\x00")
    stt = DisabledSpeechToTextProvider(voice_enabled=False)
    tts = DisabledTextToSpeechProvider(voice_enabled=True)
    vad = DisabledVoiceActivityDetector(voice_enabled=True)
    session = DisabledVoiceSessionManager()

    stt_health = await stt.check_health()
    tts_health = await tts.check_health()
    vad_health = await vad.check_health()

    assert stt_health.status == "disabled"
    assert stt_health.available is False
    assert tts_health.status == "unconfigured"
    assert tts_health.available is False
    assert vad_health.status == "unconfigured"
    assert vad_health.available is False

    with pytest.raises(FeatureNotImplementedError):
        await stt.transcribe(TranscriptionRequest(audio=audio, language="it"))
    with pytest.raises(FeatureNotImplementedError):
        await tts.synthesize(SpeechSynthesisRequest(text="Ciao", language="it"))
    with pytest.raises(FeatureNotImplementedError):
        async for _ in tts.synthesize_stream(SpeechSynthesisRequest(text="Ciao")):
            pass
    with pytest.raises(FeatureNotImplementedError):
        await vad.detect(audio)
    with pytest.raises(FeatureNotImplementedError):
        await session.start_session(mode="push_to_talk")

    await stt.aclose()
    await tts.aclose()
    await vad.aclose()
    await session.aclose()


def test_voice_config_valid_and_invalid() -> None:
    defaults = _make_settings()
    assert defaults.voice_enabled is False
    assert defaults.voice_stt_provider == "disabled"
    assert defaults.voice_tts_provider == "disabled"
    assert defaults.voice_vad_provider == "disabled"
    assert defaults.voice_mode == "push_to_talk"
    assert defaults.voice_language == "it"
    assert defaults.voice_device == "cpu"
    assert defaults.voice_sample_rate == 16000
    assert defaults.voice_channels == 1

    custom = _make_settings(
        voice_enabled=True,
        voice_stt_provider=" Faster_Whisper ",
        voice_mode="continuous",
        voice_language="IT-IT",
        voice_sample_rate=24000,
        voice_channels=2,
        voice_max_session_seconds=120,
        voice_max_audio_seconds=20,
    )
    assert custom.voice_stt_provider == "faster_whisper"
    assert custom.voice_language == "it-it"

    with pytest.raises(ValidationError):
        _make_settings(voice_sample_rate=12345)
    with pytest.raises(ValidationError):
        _make_settings(voice_channels=3)
    with pytest.raises(ValidationError):
        _make_settings(voice_stt_provider="../bad")
    with pytest.raises(ValidationError):
        _make_settings(voice_language="italiano_invalid")
    with pytest.raises(ValidationError):
        _make_settings(voice_max_session_seconds=30, voice_max_audio_seconds=60)
    with pytest.raises(ValidationError):
        _make_settings(voice_mode="invalid")


def test_voice_health_endpoint_disabled_by_default() -> None:
    app = create_app(settings=_make_settings(), provider=StubModelProvider())
    client = TestClient(app)

    response = client.get("/api/v1/voice/health")
    assert response.status_code == 200
    body = response.json()
    assert body["enabled"] is False
    assert body["status"] == "disabled"
    assert body["capabilities"] == []
    assert body["errors"] == []
    assert body["device"] == "cpu"
    assert body["stt"]["available"] is False
    assert body["tts"]["available"] is False
    assert body["vad"]["available"] is False
    assert body["stt"]["status"] == "disabled"

    # Gli endpoint chat restano inalterati.
    chat_response = client.post("/api/v1/chat", json={"message": "Ciao"})
    assert chat_response.status_code == 200


async def test_voice_disabled_flag_overrides_injected_provider_availability() -> None:
    stt = _FakeSTT()
    service = VoiceService(settings=_make_settings(voice_enabled=False), stt_provider=stt)
    health = await service.check_health()
    assert health.enabled is False
    assert health.status == "disabled"
    assert health.capabilities == []
    assert health.stt.available is False
    assert health.stt.status == "disabled"


def test_voice_health_enabled_with_placeholders_reports_unconfigured() -> None:
    settings = _make_settings(voice_enabled=True)
    app = create_app(settings=settings, provider=StubModelProvider())
    client = TestClient(app)

    response = client.get("/api/v1/voice/health")
    assert response.status_code == 200
    body = response.json()
    assert body["enabled"] is True
    assert body["status"] == "unconfigured"
    assert body["capabilities"] == []
    assert body["stt"]["status"] == "unconfigured"
    assert body["stt"]["available"] is False


def test_voice_health_reports_missing_provider_without_crashing_startup() -> None:
    settings = _make_settings(voice_enabled=True, voice_stt_provider="faster_whisper")
    app = create_app(settings=settings, provider=StubModelProvider())
    client = TestClient(app)

    response = client.get("/api/v1/voice/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "error"
    assert body["capabilities"] == []
    assert body["stt"]["status"] == "unavailable"
    assert body["stt"]["available"] is False
    assert body["stt"]["error_code"] == "voice_stt_provider_missing"
    assert "stt:voice_stt_provider_missing" in body["errors"]


def test_voice_health_supports_dependency_injection_and_degraded_state() -> None:
    created_stt: list[_FakeSTT] = []
    created_tts: list[_FakeTTS] = []
    created_vad: list[_FakeVAD] = []

    def _build_stt(_s: Settings) -> _FakeSTT:
        instance = _FakeSTT()
        created_stt.append(instance)
        return instance

    def _build_tts(_s: Settings) -> _FakeTTS:
        instance = _FakeTTS()
        created_tts.append(instance)
        return instance

    def _build_vad(_s: Settings) -> _FakeVAD:
        instance = _FakeVAD()
        created_vad.append(instance)
        return instance

    registry = build_default_voice_registry()
    registry.register_stt("fake_stt", _build_stt)
    registry.register_tts("fake_tts", _build_tts)
    registry.register_vad("fake_vad", _build_vad)

    full_settings = _make_settings(
        voice_enabled=True,
        voice_stt_provider="fake_stt",
        voice_tts_provider="fake_tts",
        voice_vad_provider="fake_vad",
    )
    app = create_app(
        settings=full_settings,
        provider=StubModelProvider(),
        voice_registry=registry,
    )
    with TestClient(app) as client:
        body = client.get("/api/v1/voice/health").json()
        assert body["status"] == "ready"
        assert set(body["capabilities"]) == {"stt", "tts", "vad", "push_to_talk", "continuous"}
    # Il shutdown FastAPI ha chiuso tutti i provider.
    assert created_stt[0].closed is True
    assert created_tts[0].closed is True
    assert created_vad[0].closed is True

    partial_settings = _make_settings(
        voice_enabled=True,
        voice_stt_provider="fake_stt",
        voice_tts_provider="disabled",
        voice_vad_provider="disabled",
    )
    partial_service = VoiceService(settings=partial_settings, registry=registry)
    partial_app = create_app(
        settings=partial_settings,
        provider=StubModelProvider(),
        voice_service=partial_service,
    )
    with TestClient(partial_app) as client:
        body = client.get("/api/v1/voice/health").json()
        assert body["status"] == "degraded"
        assert body["capabilities"] == ["stt"]
    assert created_stt[1].closed is True


async def test_voice_service_handles_init_health_errors_and_safe_aclose() -> None:
    registry = build_default_voice_registry()

    def _broken_factory(_s: Settings) -> SpeechToTextProvider:
        raise RuntimeError("init boom")

    registry.register_stt("broken_stt", _broken_factory)
    service = VoiceService(
        settings=_make_settings(voice_enabled=True, voice_stt_provider="broken_stt"),
        registry=registry,
    )
    health = await service.check_health()
    assert health.status == "error"
    assert health.stt.error_code == "voice_stt_init_error"
    assert "stt:voice_stt_init_error" in health.errors

    failing_stt = _FakeSTT(fail_health=True)
    failing_tts = _FakeTTS(fail_close=True)
    ok_vad = _FakeVAD()
    session_mgr = _FakeSessionManager()
    service2 = VoiceService(
        settings=_make_settings(voice_enabled=True),
        stt_provider=failing_stt,
        tts_provider=failing_tts,
        vad_provider=ok_vad,
        session_manager=session_mgr,
    )
    health2 = await service2.check_health()
    assert health2.status == "degraded"
    assert health2.stt.status == "error"
    assert health2.stt.error_code == "voice_stt_health_error"

    await service2.aclose()
    assert failing_stt.closed is True
    assert failing_tts.closed is True
    assert ok_vad.closed is True
    assert session_mgr.closed is True
