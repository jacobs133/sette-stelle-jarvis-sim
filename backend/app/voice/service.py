"""Servizio di orchestrazione e diagnostica del sottosistema vocale (Fase V2).

Coordina i provider STT, TTS, VAD e ``VoiceSessionManager`` tramite dependency
injection e ``VoiceRegistry`` senza toccare ``ChatService`` o gli endpoint chat.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.config import Settings
from app.errors import VoiceProviderNotFoundError
from app.voice.base import (
    SpeechToTextProvider,
    TextToSpeechProvider,
    VoiceActivityDetector,
    VoiceComponent,
    VoiceComponentHealth,
    VoiceComponentKind,
    VoiceSessionManager,
    VoiceSystemStatus,
)
from app.voice.disabled import (
    DisabledSpeechToTextProvider,
    DisabledTextToSpeechProvider,
    DisabledVoiceActivityDetector,
    DisabledVoiceSessionManager,
)
from app.voice.registry import VoiceRegistry, build_default_voice_registry
from app.voice.schemas import VoiceComponentHealthResponse, VoiceHealthResponse

logger = logging.getLogger("jarvis.voice")


def _health_to_response(health: VoiceComponentHealth) -> VoiceComponentHealthResponse:
    return VoiceComponentHealthResponse(
        provider=health.provider,
        status=health.status,
        configured=health.configured,
        initialized=health.initialized,
        available=health.available,
        capabilities=list(health.capabilities),
        message=health.message,
        error_code=health.error_code,
    )


class VoiceService:
    """Gestisce ciclo di vita, stato reale e chiusura dei componenti vocali."""

    def __init__(
        self,
        *,
        settings: Settings,
        registry: VoiceRegistry | None = None,
        stt_provider: SpeechToTextProvider | None = None,
        tts_provider: TextToSpeechProvider | None = None,
        vad_provider: VoiceActivityDetector | None = None,
        session_manager: VoiceSessionManager | None = None,
    ) -> None:
        self._settings = settings
        self._registry = registry or build_default_voice_registry()
        self._init_errors: dict[VoiceComponentKind, VoiceComponentHealth] = {}

        if not settings.voice_enabled:
            self._stt: SpeechToTextProvider = stt_provider or DisabledSpeechToTextProvider(
                voice_enabled=False
            )
            self._tts: TextToSpeechProvider = tts_provider or DisabledTextToSpeechProvider(
                voice_enabled=False
            )
            self._vad: VoiceActivityDetector = vad_provider or DisabledVoiceActivityDetector(
                voice_enabled=False
            )
            self._session_manager: VoiceSessionManager = (
                session_manager or DisabledVoiceSessionManager()
            )
        else:
            self._stt = stt_provider or self._resolve_stt()
            self._tts = tts_provider or self._resolve_tts()
            self._vad = vad_provider or self._resolve_vad()
            self._session_manager = session_manager or self._resolve_session_manager()

    @property
    def registry(self) -> VoiceRegistry:
        return self._registry

    @property
    def stt(self) -> SpeechToTextProvider:
        return self._stt

    @property
    def tts(self) -> TextToSpeechProvider:
        return self._tts

    @property
    def vad(self) -> VoiceActivityDetector:
        return self._vad

    @property
    def session_manager(self) -> VoiceSessionManager:
        return self._session_manager

    def _record_missing_provider(
        self, kind: VoiceComponentKind, provider_name: str, error: VoiceProviderNotFoundError
    ) -> None:
        self._init_errors[kind] = VoiceComponentHealth(
            kind=kind,
            provider=provider_name,
            status="unavailable",
            configured=True,
            initialized=False,
            available=False,
            capabilities=(),
            message=error.message,
            error_code=error.code,
        )
        logger.warning(
            "Provider vocale configurato non disponibile nel registry",
            extra={
                "event": "voice_provider_missing",
                "voice_component": kind,
                "provider": provider_name,
                "error_code": error.code,
            },
        )

    def _record_init_failure(
        self, kind: VoiceComponentKind, provider_name: str, exc: Exception
    ) -> None:
        self._init_errors[kind] = VoiceComponentHealth(
            kind=kind,
            provider=provider_name,
            status="error",
            configured=True,
            initialized=False,
            available=False,
            capabilities=(),
            message=f"Errore di inizializzazione del componente {kind.upper()} '{provider_name}'.",
            error_code=f"voice_{kind}_init_error",
        )
        logger.error(
            "Errore durante l'inizializzazione del provider vocale",
            extra={
                "event": "voice_init_error",
                "voice_component": kind,
                "provider": provider_name,
                "error_code": f"voice_{kind}_init_error",
            },
            exc_info=exc,
        )

    def _resolve_stt(self) -> SpeechToTextProvider:
        name = self._settings.voice_stt_provider
        try:
            return self._registry.create_stt(name, self._settings)
        except VoiceProviderNotFoundError as exc:
            self._record_missing_provider("stt", name, exc)
            return DisabledSpeechToTextProvider(voice_enabled=True, reason=exc.message)
        except Exception as exc:
            self._record_init_failure("stt", name, exc)
            return DisabledSpeechToTextProvider(
                voice_enabled=True,
                reason=f"Inizializzazione STT '{name}' fallita.",
            )

    def _resolve_tts(self) -> TextToSpeechProvider:
        name = self._settings.voice_tts_provider
        try:
            return self._registry.create_tts(name, self._settings)
        except VoiceProviderNotFoundError as exc:
            self._record_missing_provider("tts", name, exc)
            return DisabledTextToSpeechProvider(voice_enabled=True, reason=exc.message)
        except Exception as exc:
            self._record_init_failure("tts", name, exc)
            return DisabledTextToSpeechProvider(
                voice_enabled=True,
                reason=f"Inizializzazione TTS '{name}' fallita.",
            )

    def _resolve_vad(self) -> VoiceActivityDetector:
        name = self._settings.voice_vad_provider
        try:
            return self._registry.create_vad(name, self._settings)
        except VoiceProviderNotFoundError as exc:
            self._record_missing_provider("vad", name, exc)
            return DisabledVoiceActivityDetector(voice_enabled=True, reason=exc.message)
        except Exception as exc:
            self._record_init_failure("vad", name, exc)
            return DisabledVoiceActivityDetector(
                voice_enabled=True,
                reason=f"Inizializzazione VAD '{name}' fallita.",
            )

    def _resolve_session_manager(self) -> VoiceSessionManager:
        try:
            return self._registry.create_session_manager("disabled", self._settings)
        except Exception as exc:
            logger.warning(
                "Fallback al session manager disabilitato per errore di inizializzazione",
                extra={
                    "event": "voice_session_init_error",
                    "voice_component": "session_manager",
                    "error_code": "voice_session_init_error",
                },
                exc_info=exc,
            )
            return DisabledVoiceSessionManager()

    async def _inspect_component(self, component: VoiceComponent) -> VoiceComponentHealth:
        if not self._settings.voice_enabled:
            return VoiceComponentHealth(
                kind=component.kind,
                provider=component.name,
                status="disabled",
                configured=False,
                initialized=False,
                available=False,
                capabilities=(),
                message=(
                    f"{component.kind.upper()} disabilitato dalla configurazione "
                    "(JARVIS_VOICE_ENABLED=false)."
                ),
                error_code=None,
            )

        init_error = self._init_errors.get(component.kind)
        if init_error is not None:
            return init_error

        try:
            return await component.check_health()
        except Exception as exc:
            code = f"voice_{component.kind}_health_error"
            logger.error(
                "Errore durante il controllo stato del componente vocale",
                extra={
                    "event": "voice_health_error",
                    "voice_component": component.kind,
                    "provider": component.name,
                    "error_code": code,
                },
                exc_info=exc,
            )
            return VoiceComponentHealth(
                kind=component.kind,
                provider=component.name,
                status="error",
                configured=True,
                initialized=component.initialized,
                available=False,
                capabilities=(),
                message=f"Controllo stato fallito per il componente {component.kind.upper()}.",
                error_code=code,
            )

    def _compute_capabilities(
        self,
        stt: VoiceComponentHealth,
        tts: VoiceComponentHealth,
        vad: VoiceComponentHealth,
    ) -> list[str]:
        if not self._settings.voice_enabled:
            return []
        caps: list[str] = []
        if stt.available:
            caps.append("stt")
        if tts.available:
            caps.append("tts")
        if vad.available:
            caps.append("vad")
        if stt.available and tts.available:
            caps.append("push_to_talk")
        if stt.available and tts.available and vad.available:
            caps.append("continuous")
        return caps

    def _compute_overall_status(
        self, components: tuple[VoiceComponentHealth, ...]
    ) -> VoiceSystemStatus:
        if not self._settings.voice_enabled:
            return "disabled"

        available_count = sum(1 for item in components if item.available)
        has_error = any(item.status in {"error", "unavailable"} for item in components)

        if available_count == len(components) and all(item.initialized for item in components):
            return "ready"
        if available_count > 0:
            return "degraded"
        if has_error:
            return "error"
        return "unconfigured"

    async def check_health(self) -> VoiceHealthResponse:
        """Restituisce lo stato reale e aggregato del sottosistema vocale."""
        stt_health = await self._inspect_component(self._stt)
        tts_health = await self._inspect_component(self._tts)
        vad_health = await self._inspect_component(self._vad)
        components = (stt_health, tts_health, vad_health)

        errors = [
            f"{item.kind}:{item.error_code}"
            for item in components
            if item.error_code is not None
        ]

        return VoiceHealthResponse(
            enabled=self._settings.voice_enabled,
            status=self._compute_overall_status(components),
            mode=self._settings.voice_mode,
            language=self._settings.voice_language,
            device=self._settings.voice_device,
            sample_rate=self._settings.voice_sample_rate,
            channels=self._settings.voice_channels,
            max_session_seconds=self._settings.voice_max_session_seconds,
            max_audio_seconds=self._settings.voice_max_audio_seconds,
            capabilities=self._compute_capabilities(stt_health, tts_health, vad_health),
            errors=errors,
            stt=_health_to_response(stt_health),
            tts=_health_to_response(tts_health),
            vad=_health_to_response(vad_health),
            checked_at=datetime.now(timezone.utc),
        )

    async def aclose(self) -> None:
        """Chiude tutti i componenti vocali senza propagare eccezioni bloccanti."""
        for label, target in (
            ("session_manager", self._session_manager),
            ("stt", self._stt),
            ("tts", self._tts),
            ("vad", self._vad),
        ):
            try:
                await target.aclose()
            except Exception as exc:
                logger.warning(
                    "Errore durante la chiusura del componente vocale",
                    extra={
                        "event": "voice_close_error",
                        "voice_component": label,
                        "error_code": f"voice_{label}_close_error",
                    },
                    exc_info=exc,
                )
