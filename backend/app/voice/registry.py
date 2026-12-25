"""Registro centrale e testabile dei componenti vocali (nessun singleton globale)."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TypeVar

from app.config import Settings
from app.errors import VoiceProviderNotFoundError
from app.voice.base import (
    SpeechToTextProvider,
    TextToSpeechProvider,
    VoiceActivityDetector,
    VoiceSessionManager,
)
from app.voice.disabled import (
    DisabledSpeechToTextProvider,
    DisabledTextToSpeechProvider,
    DisabledVoiceActivityDetector,
    DisabledVoiceSessionManager,
)

_T = TypeVar("_T")
_PROVIDER_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

STTFactory = Callable[[Settings], SpeechToTextProvider]
TTSFactory = Callable[[Settings], TextToSpeechProvider]
VADFactory = Callable[[Settings], VoiceActivityDetector]
SessionManagerFactory = Callable[[Settings], VoiceSessionManager]


def _normalize_name(name: str) -> str:
    cleaned = name.strip().lower()
    if not cleaned:
        raise ValueError("Il nome del provider vocale non può essere vuoto.")
    if not _PROVIDER_NAME_PATTERN.fullmatch(cleaned):
        raise ValueError(
            "Il nome del provider vocale accetta solo lettere minuscole, numeri, '-' e '_'."
        )
    return cleaned


class VoiceRegistry:
    """Registry basato su istanza per registrare e istanziare provider vocali."""

    def __init__(self) -> None:
        self._stt: dict[str, STTFactory] = {}
        self._tts: dict[str, TTSFactory] = {}
        self._vad: dict[str, VADFactory] = {}
        self._session_managers: dict[str, SessionManagerFactory] = {}

    def register_stt(self, name: str, factory: STTFactory) -> None:
        self._stt[_normalize_name(name)] = factory

    def register_tts(self, name: str, factory: TTSFactory) -> None:
        self._tts[_normalize_name(name)] = factory

    def register_vad(self, name: str, factory: VADFactory) -> None:
        self._vad[_normalize_name(name)] = factory

    def register_session_manager(self, name: str, factory: SessionManagerFactory) -> None:
        self._session_managers[_normalize_name(name)] = factory

    def list_stt_providers(self) -> list[str]:
        return sorted(self._stt.keys())

    def list_tts_providers(self) -> list[str]:
        return sorted(self._tts.keys())

    def list_vad_providers(self) -> list[str]:
        return sorted(self._vad.keys())

    def list_session_managers(self) -> list[str]:
        return sorted(self._session_managers.keys())

    def _create(
        self,
        *,
        kind: str,
        store: dict[str, Callable[[Settings], _T]],
        name: str,
        settings: Settings,
    ) -> _T:
        key = _normalize_name(name)
        factory = store.get(key)
        if factory is None:
            raise VoiceProviderNotFoundError(
                f"Provider {kind.upper()} '{key}' non registrato.",
                code=f"voice_{kind}_provider_missing",
            )
        return factory(settings)

    def create_stt(self, name: str, settings: Settings) -> SpeechToTextProvider:
        return self._create(kind="stt", store=self._stt, name=name, settings=settings)

    def create_tts(self, name: str, settings: Settings) -> TextToSpeechProvider:
        return self._create(kind="tts", store=self._tts, name=name, settings=settings)

    def create_vad(self, name: str, settings: Settings) -> VoiceActivityDetector:
        return self._create(kind="vad", store=self._vad, name=name, settings=settings)

    def create_session_manager(self, name: str, settings: Settings) -> VoiceSessionManager:
        return self._create(
            kind="session",
            store=self._session_managers,
            name=name,
            settings=settings,
        )


def build_default_voice_registry() -> VoiceRegistry:
    """Restituisce un nuovo registry con provider disabilitati e provider locali V3."""
    from app.voice.providers import (
        FasterWhisperSttProvider,
        LocalVoiceSessionManager,
        PiperTtsProvider,
        SileroVadProvider,
    )

    registry = VoiceRegistry()
    registry.register_stt(
        "disabled",
        lambda settings: DisabledSpeechToTextProvider(voice_enabled=settings.voice_enabled),
    )
    registry.register_tts(
        "disabled",
        lambda settings: DisabledTextToSpeechProvider(voice_enabled=settings.voice_enabled),
    )
    registry.register_vad(
        "disabled",
        lambda settings: DisabledVoiceActivityDetector(voice_enabled=settings.voice_enabled),
    )
    registry.register_session_manager("disabled", lambda _settings: DisabledVoiceSessionManager())

    registry.register_stt(
        "faster_whisper",
        lambda settings: FasterWhisperSttProvider(
            model_name=settings.voice_stt_model,
            device=settings.voice_device,
            compute_type=settings.voice_stt_compute_type,
            cpu_threads=settings.voice_stt_cpu_threads,
            language=settings.voice_language,
            models_dir=settings.resolve_whisper_models_dir(),
            offline_only=settings.voice_offline_only,
        ),
    )
    registry.register_tts(
        "piper",
        lambda settings: PiperTtsProvider(
            default_voice=settings.voice_tts_voice,
            models_dir=settings.resolve_piper_models_dir(),
            piper_bin=settings.voice_piper_bin,
        ),
    )
    registry.register_vad(
        "silero_vad",
        lambda settings: SileroVadProvider(
            model_path=settings.resolve_vad_model_path(),
            threshold=settings.voice_vad_threshold,
        ),
    )
    registry.register_session_manager("local", lambda _settings: LocalVoiceSessionManager())
    return registry
