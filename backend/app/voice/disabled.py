"""Implementazioni placeholder esplicitamente disabilitate (Fase V2).

Non simulano trascrizione, sintesi vocale o rilevamento del parlato:
dichiarano sempre ``available=False`` e sollevano errori espliciti se invocate.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from app.errors import FeatureNotImplementedError
from app.voice.base import (
    AudioBuffer,
    SpeechSynthesisRequest,
    SpeechSynthesisResult,
    SpeechToTextProvider,
    TextToSpeechProvider,
    TranscriptionRequest,
    TranscriptionResult,
    VadFrameResult,
    VoiceActivityDetector,
    VoiceComponentHealth,
    VoiceComponentKind,
    VoiceComponentStatus,
    VoiceMode,
    VoiceSessionInfo,
    VoiceSessionManager,
)


def _disabled_health(
    *,
    kind: VoiceComponentKind,
    voice_enabled: bool,
    label: str,
    reason: str | None = None,
) -> VoiceComponentHealth:
    status: VoiceComponentStatus = "unconfigured" if voice_enabled else "disabled"
    if reason:
        message = reason
    elif voice_enabled:
        message = f"{label} non ancora configurato nella fase V2."
    else:
        message = f"{label} disabilitato dalla configurazione (JARVIS_VOICE_ENABLED=false)."
    return VoiceComponentHealth(
        kind=kind,
        provider="disabled",
        status=status,
        configured=False,
        initialized=False,
        available=False,
        capabilities=(),
        message=message,
        error_code=None,
    )


class DisabledSpeechToTextProvider(SpeechToTextProvider):
    """Placeholder STT: segnala esplicitamente assenza di motore reale."""

    def __init__(self, *, voice_enabled: bool = False, reason: str | None = None) -> None:
        self._voice_enabled = voice_enabled
        self._reason = reason
        self._closed = False

    @property
    def name(self) -> str:
        return "disabled"

    @property
    def initialized(self) -> bool:
        return False

    async def initialize(self) -> None:
        return None

    async def check_health(self) -> VoiceComponentHealth:
        return _disabled_health(
            kind=self.kind,
            voice_enabled=self._voice_enabled,
            label="Speech-to-Text (STT)",
            reason=self._reason,
        )

    async def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
        raise FeatureNotImplementedError(
            "Speech-to-Text non ancora configurato: previsto nella fase V3.",
            code="voice_stt_unconfigured",
        )

    async def aclose(self) -> None:
        self._closed = True


class DisabledTextToSpeechProvider(TextToSpeechProvider):
    """Placeholder TTS: segnala esplicitamente assenza di motore reale."""

    def __init__(self, *, voice_enabled: bool = False, reason: str | None = None) -> None:
        self._voice_enabled = voice_enabled
        self._reason = reason
        self._closed = False

    @property
    def name(self) -> str:
        return "disabled"

    @property
    def initialized(self) -> bool:
        return False

    async def initialize(self) -> None:
        return None

    async def check_health(self) -> VoiceComponentHealth:
        return _disabled_health(
            kind=self.kind,
            voice_enabled=self._voice_enabled,
            label="Text-to-Speech (TTS)",
            reason=self._reason,
        )

    async def synthesize(self, request: SpeechSynthesisRequest) -> SpeechSynthesisResult:
        raise FeatureNotImplementedError(
            "Text-to-Speech non ancora configurato: previsto nella fase V3.",
            code="voice_tts_unconfigured",
        )

    def synthesize_stream(self, request: SpeechSynthesisRequest) -> AsyncIterator[AudioBuffer]:
        async def _empty_error() -> AsyncIterator[AudioBuffer]:
            raise FeatureNotImplementedError(
                "Streaming Text-to-Speech non ancora configurato: previsto nella fase V3.",
                code="voice_tts_unconfigured",
            )
            if False:  # pragma: no cover
                yield

        return _empty_error()

    async def aclose(self) -> None:
        self._closed = True


class DisabledVoiceActivityDetector(VoiceActivityDetector):
    """Placeholder VAD: segnala esplicitamente assenza di detector reale."""

    def __init__(self, *, voice_enabled: bool = False, reason: str | None = None) -> None:
        self._voice_enabled = voice_enabled
        self._reason = reason
        self._closed = False

    @property
    def name(self) -> str:
        return "disabled"

    @property
    def initialized(self) -> bool:
        return False

    async def initialize(self) -> None:
        return None

    async def check_health(self) -> VoiceComponentHealth:
        return _disabled_health(
            kind=self.kind,
            voice_enabled=self._voice_enabled,
            label="Voice Activity Detection (VAD)",
            reason=self._reason,
        )

    async def detect(self, audio: AudioBuffer) -> VadFrameResult:
        raise FeatureNotImplementedError(
            "Voice Activity Detection non ancora configurato: previsto nella fase V4.",
            code="voice_vad_unconfigured",
        )

    async def reset(self) -> None:
        return None

    async def aclose(self) -> None:
        self._closed = True


class DisabledVoiceSessionManager(VoiceSessionManager):
    """Placeholder session manager: nessuna sessione vocale avviabile in V2."""

    def __init__(self) -> None:
        self._closed = False

    @property
    def active_session(self) -> VoiceSessionInfo | None:
        return None

    async def start_session(
        self,
        *,
        mode: VoiceMode,
        conversation_id: str | None = None,
    ) -> VoiceSessionInfo:
        raise FeatureNotImplementedError(
            "Le sessioni vocali non sono ancora attive: previste in V3/V4.",
            code="voice_session_unconfigured",
        )

    async def stop_session(self, session_id: str) -> None:
        return None

    async def aclose(self) -> None:
        self._closed = True
