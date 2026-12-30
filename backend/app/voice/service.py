"""Servizio di orchestrazione e diagnostica del sottosistema vocale (V2 + V3).

Coordina i provider STT, TTS, VAD e ``VoiceSessionManager`` tramite dependency
injection e ``VoiceRegistry`` senza toccare ``ChatService`` o gli endpoint chat.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Literal

from app.config import ALLOWED_VOICE_SAMPLE_RATES, Settings
from app.errors import JarvisError, VoiceProviderNotFoundError
from app.voice.base import (
    AudioBuffer,
    AudioFormat,
    SpeechSynthesisRequest,
    SpeechToTextProvider,
    TextToSpeechProvider,
    TranscriptionRequest,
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
from app.voice.providers.audio_utils import pcm_to_wav_bytes, rms_energy
from app.voice.providers.installer import (
    VOICE_MODEL_CATALOG,
    find_model_spec,
    install_voice_model,
    is_model_installed,
    load_persisted_voice_config,
    save_persisted_voice_config,
)
from app.voice.providers.piper_tts import list_installed_piper_voices
from app.voice.providers.session_manager import LocalVoiceSessionManager
from app.voice.registry import VoiceRegistry, build_default_voice_registry
from app.voice.schemas import (
    VoiceCatalogResponse,
    VoiceComponentHealthResponse,
    VoiceConfigResponse,
    VoiceConfigUpdateRequest,
    VoiceHealthResponse,
    VoiceInterruptResponse,
    VoiceModelInfo,
    VoiceModelInstallResponse,
    VoiceTranscribeResponse,
)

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


def _parse_iso_timestamp(raw: object) -> float | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _extract_voice_updates_from_app_settings(values: dict[str, object]) -> dict[str, object]:
    updates: dict[str, object] = {}
    if isinstance(values.get("voice"), bool):
        updates["voice_enabled"] = values["voice"]
    vm = values.get("voice_mode")
    if vm in {"push_to_talk", "wake_word", "continuous"}:
        updates["voice_mode"] = vm
    for flat_src, settings_dst in (
        ("voice_language", "voice_language"),
        ("tts_voice", "voice_tts_voice"),
        ("tts_speed", "voice_tts_speed"),
        ("tts_volume", "voice_tts_volume"),
        ("microphone_device_id", "voice_microphone_device_id"),
        ("voice_max_audio_seconds", "voice_max_audio_seconds"),
        ("vad_threshold", "voice_vad_threshold"),
    ):
        if flat_src in values and values[flat_src] is not None:
            updates[settings_dst] = values[flat_src]
    ve = values.get("voice_engine")
    if isinstance(ve, dict):
        for src_k, dst_k in (
            ("stt_provider", "voice_stt_provider"),
            ("tts_provider", "voice_tts_provider"),
            ("vad_provider", "voice_vad_provider"),
            ("stt_model", "voice_stt_model"),
            ("device", "voice_device"),
        ):
            if ve.get(src_k):
                updates[dst_k] = ve[src_k]
    return updates


def _extract_voice_updates_from_legacy_dict(persisted: dict[str, object]) -> dict[str, object]:
    updates: dict[str, object] = {}
    key_map = {
        "enabled": "voice_enabled",
        "stt_provider": "voice_stt_provider",
        "tts_provider": "voice_tts_provider",
        "vad_provider": "voice_vad_provider",
        "stt_model": "voice_stt_model",
        "tts_voice": "voice_tts_voice",
        "tts_speed": "voice_tts_speed",
        "tts_volume": "voice_tts_volume",
        "language": "voice_language",
        "device": "voice_device",
        "mode": "voice_mode",
        "vad_threshold": "voice_vad_threshold",
        "max_audio_seconds": "voice_max_audio_seconds",
        "microphone_device_id": "voice_microphone_device_id",
    }
    for src, dest in key_map.items():
        if src in persisted and persisted[src] is not None:
            updates[dest] = persisted[src]
    return updates


def apply_persisted_voice_config(settings: Settings) -> Settings:
    """Applica le preferenze vocali salvate in ``<data_dir>/settings/voice.json`` se presenti."""
    config_path = settings.resolve_voice_config_path()
    persisted = load_persisted_voice_config(config_path)
    if not persisted:
        return settings
    updates = _extract_voice_updates_from_legacy_dict(persisted)
    if not updates:
        return settings
    try:
        return settings.model_copy(update=updates)
    except Exception:
        return settings


def resolve_startup_voice_settings(
    settings: Settings,
    consolidated_values: dict[str, object],
    *,
    app_settings_path: object | None = None,
) -> Settings:
    """Riconcilia ``app_settings.json`` e ``voice.json`` scegliendo la fonte più recente senza perdere provider reali."""
    config_path = settings.resolve_voice_config_path()
    voice_raw = load_persisted_voice_config(config_path)
    legacy_updates = _extract_voice_updates_from_legacy_dict(voice_raw) if voice_raw else {}
    app_updates = _extract_voice_updates_from_app_settings(consolidated_values)

    app_has_file = False
    if app_settings_path is not None and hasattr(app_settings_path, "is_file"):
        try:
            app_has_file = bool(app_settings_path.is_file())
        except OSError:
            app_has_file = False

    if not legacy_updates and not app_has_file:
        return settings
    if not legacy_updates:
        merged = dict(app_updates)
    elif not app_has_file:
        merged = dict(legacy_updates)
    else:
        app_ts = _parse_iso_timestamp(consolidated_values.get("updated_at"))
        voice_ts = _parse_iso_timestamp(voice_raw.get("updated_at"))
        if voice_ts is None and config_path is not None:
            try:
                voice_ts = config_path.stat().st_mtime
            except OSError:
                voice_ts = None
        if app_ts is None and app_settings_path is not None and hasattr(app_settings_path, "stat"):
            try:
                app_ts = app_settings_path.stat().st_mtime
            except OSError:
                app_ts = None

        app_is_newer = app_ts is not None and (voice_ts is None or app_ts >= voice_ts)
        if app_is_newer:
            merged = dict(legacy_updates)
            merged.update(app_updates)
            # Non azzerare provider reali (es. piper/faster_whisper/silero_vad) con placeholder 'disabled'.
            for pk in ("voice_stt_provider", "voice_tts_provider", "voice_vad_provider"):
                if merged.get(pk) == "disabled" and legacy_updates.get(pk) not in (None, "", "disabled"):
                    merged[pk] = legacy_updates[pk]
        else:
            merged = dict(app_updates)
            merged.update(legacy_updates)

    # Se la voce è attiva ma tutti i provider sono ancora 'disabled', attiva i provider locali V3.
    if merged.get("voice_enabled") is True:
        if merged.get("voice_stt_provider", settings.voice_stt_provider) == "disabled" and legacy_updates.get("voice_stt_provider") not in (None, "disabled"):
            merged["voice_stt_provider"] = legacy_updates["voice_stt_provider"]
        if merged.get("voice_tts_provider", settings.voice_tts_provider) == "disabled" and legacy_updates.get("voice_tts_provider") not in (None, "disabled"):
            merged["voice_tts_provider"] = legacy_updates["voice_tts_provider"]
        if merged.get("voice_vad_provider", settings.voice_vad_provider) == "disabled" and legacy_updates.get("voice_vad_provider") not in (None, "disabled"):
            merged["voice_vad_provider"] = legacy_updates["voice_vad_provider"]

    if not merged:
        return settings
    try:
        return settings.model_copy(update=merged)
    except Exception:
        return settings


class VoiceService:
    """Gestisce ciclo di vita, orchestrazione STT/TTS/VAD, cancellazione e stato reale."""

    def __init__(
        self,
        *,
        settings: Settings,
        registry: VoiceRegistry | None = None,
        stt_provider: SpeechToTextProvider | None = None,
        tts_provider: TextToSpeechProvider | None = None,
        vad_provider: VoiceActivityDetector | None = None,
        session_manager: VoiceSessionManager | None = None,
        lease_coordinator: object | None = None,
        on_config_saved: object | None = None,
    ) -> None:
        self._settings = settings
        self._registry = registry or build_default_voice_registry()
        self._init_errors: dict[VoiceComponentKind, VoiceComponentHealth] = {}
        self._injected_stt = stt_provider
        self._injected_tts = tts_provider
        self._injected_vad = vad_provider
        self._injected_session_manager = session_manager
        self._leases = lease_coordinator
        self._on_config_saved = on_config_saved
        self._build_components()

    async def _acquire_voice_lease(self, *, owner: str, model: str | None) -> str | None:
        coord = self._leases
        if coord is None or not hasattr(coord, "acquire"):
            return None
        # Su CPU non riserviamo VRAM, ma tracciamo il turno vocale a priorità massima (voice_rt).
        requested_vram = 1.5 if self._settings.voice_device in {"cuda", "auto"} else 0.0
        try:
            res = await coord.acquire(
                workload="voice_rt",
                owner=owner,
                model=model,
                requested_vram_gb=requested_vram,
                wait_timeout_seconds=3.0,
            )
            return str(res.lease.id) if res.lease is not None else None
        except Exception:
            return None

    def _release_voice_lease(self, lease_id: str | None, *, reason: str = "voice_completed") -> None:
        if not lease_id:
            return
        coord = self._leases
        if coord is not None and hasattr(coord, "release"):
            try:
                coord.release(lease_id, reason=reason)
            except Exception:
                pass

    def _build_components(self) -> None:
        self._init_errors.clear()
        if not self._settings.voice_enabled:
            self._stt: SpeechToTextProvider = (
                self._injected_stt or DisabledSpeechToTextProvider(voice_enabled=False)
            )
            self._tts: TextToSpeechProvider = (
                self._injected_tts or DisabledTextToSpeechProvider(voice_enabled=False)
            )
            self._vad: VoiceActivityDetector = (
                self._injected_vad or DisabledVoiceActivityDetector(voice_enabled=False)
            )
            self._session_manager: VoiceSessionManager = (
                self._injected_session_manager or DisabledVoiceSessionManager()
            )
        else:
            self._stt = self._injected_stt or self._resolve_stt()
            self._tts = self._injected_tts or self._resolve_tts()
            self._vad = self._injected_vad or self._resolve_vad()
            self._session_manager = self._injected_session_manager or self._resolve_session_manager()

    @property
    def registry(self) -> VoiceRegistry:
        return self._registry

    @property
    def settings(self) -> Settings:
        return self._settings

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
        for candidate in ("local", "disabled"):
            try:
                return self._registry.create_session_manager(candidate, self._settings)
            except Exception as exc:
                if candidate == "disabled":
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

    def _ensure_voice_enabled(self) -> None:
        if not self._settings.voice_enabled:
            raise JarvisError(
                "Assistente vocale disattivato. Attivalo nella sezione Voce delle Impostazioni.",
                code="voice_disabled",
                status_code=503,
            )

    def _is_turn_cancelled(self, turn_id: str | None) -> bool:
        if isinstance(self._session_manager, LocalVoiceSessionManager):
            return self._session_manager.is_turn_cancelled(turn_id)
        return False

    async def interrupt(self, turn_id: str | None = None) -> VoiceInterruptResponse:
        """Interrompe immediatamente eventuale turno vocale e subprocess TTS attivo."""
        cancelled_id: str | None = None
        if isinstance(self._session_manager, LocalVoiceSessionManager):
            cancelled_id = await self._session_manager.cancel_turn(turn_id)
        elif self._session_manager.active_session is not None:
            cancelled_id = turn_id or self._session_manager.active_session.session_id
            await self._session_manager.stop_session(cancelled_id)

        cancel_hook = getattr(self._tts, "cancel_active", None)
        if callable(cancel_hook):
            await cancel_hook()

        return VoiceInterruptResponse(interrupted=True, turn_id=cancelled_id or turn_id)

    async def transcribe_pcm(
        self,
        *,
        pcm_bytes: bytes,
        sample_rate: int | None = None,
        channels: int | None = None,
        language: str | None = None,
        turn_id: str | None = None,
    ) -> VoiceTranscribeResponse:
        """Trascrive un buffer PCM signed 16-bit in memoria (zero file su disco)."""
        self._ensure_voice_enabled()

        rate = sample_rate or self._settings.voice_sample_rate
        ch = channels or self._settings.voice_channels
        if rate not in ALLOWED_VOICE_SAMPLE_RATES:
            raise JarvisError(
                f"Sample rate non supportato ({rate} Hz).",
                code="voice_invalid_sample_rate",
                status_code=400,
            )
        if ch not in (1, 2):
            raise JarvisError("Sono supportati solo 1 o 2 canali audio.", code="voice_invalid_channels", status_code=400)

        max_bytes = self._settings.voice_max_audio_seconds * rate * ch * 2
        if not pcm_bytes:
            raise JarvisError("Buffer audio vuoto.", code="voice_empty_audio", status_code=400)
        if len(pcm_bytes) > max_bytes:
            raise JarvisError(
                f"Registrazione troppo lunga (limite: {self._settings.voice_max_audio_seconds}s).",
                code="voice_audio_too_long",
                status_code=413,
            )

        if isinstance(self._session_manager, LocalVoiceSessionManager):
            turn = await self._session_manager.begin_turn(turn_id=turn_id, mode="push_to_talk")
            if turn.cancelled:
                return VoiceTranscribeResponse(
                    text="",
                    provider=self._stt.name,
                    language=language or self._settings.voice_language,
                    duration_ms=0,
                    turn_id=turn.turn_id,
                    speech_detected=False,
                )
            active_turn_id: str | None = turn.turn_id
        else:
            active_turn_id = turn_id

        audio = AudioBuffer(
            data=pcm_bytes,
            format=AudioFormat(sample_rate=rate, channels=ch, sample_width_bytes=2, encoding="pcm_s16le"),
        )

        # Se VAD locale è pronto, filtra soltanto il vero silenzio (RMS quasi nullo)
        # prima di impegnare la CPU su Whisper: in Push-to-Talk esplicito la voce
        # a basso volume non deve mai essere scartata da una soglia VAD troppo severa.
        vad_probability: float | None = None
        signal_rms = rms_energy(pcm_bytes, "pcm_s16le")
        vad_health = await self._inspect_component(self._vad)
        if vad_health.available and self._vad.name != "disabled":
            try:
                await self._vad.reset()
                vad_result = await self._vad.detect(audio)
                vad_probability = round(vad_result.probability, 4)
                if not vad_result.is_speech and signal_rms < 0.002:
                    return VoiceTranscribeResponse(
                        text="",
                        provider=self._stt.name,
                        language=language or self._settings.voice_language,
                        duration_ms=0,
                        turn_id=active_turn_id,
                        speech_detected=False,
                        vad_probability=vad_probability,
                    )
            except Exception as exc:
                logger.warning(
                    "VAD locale fallito durante la verifica vocale: proseguo direttamente con STT",
                    extra={
                        "event": "voice_vad_fallback",
                        "voice_component": "vad",
                        "provider": self._vad.name,
                    },
                    exc_info=exc,
                )

        if self._is_turn_cancelled(active_turn_id):
            return VoiceTranscribeResponse(
                text="",
                provider=self._stt.name,
                language=language or self._settings.voice_language,
                duration_ms=0,
                turn_id=active_turn_id,
                speech_detected=False,
                vad_probability=vad_probability,
            )

        voice_lease_id = await self._acquire_voice_lease(
            owner=f"voice_stt:{active_turn_id or 'ptt'}",
            model=f"whisper:{self._settings.voice_stt_model}",
        )
        try:
            result = await self._stt.transcribe(
                TranscriptionRequest(audio=audio, language=language or self._settings.voice_language)
            )
        finally:
            self._release_voice_lease(voice_lease_id, reason="voice_stt_done")

        if self._is_turn_cancelled(active_turn_id):
            return VoiceTranscribeResponse(
                text="",
                provider=result.provider,
                language=result.language,
                duration_ms=result.duration_ms,
                turn_id=active_turn_id,
                speech_detected=False,
                vad_probability=vad_probability,
            )

        return VoiceTranscribeResponse(
            text=result.text,
            provider=result.provider,
            language=result.language,
            duration_ms=result.duration_ms,
            turn_id=active_turn_id,
            speech_detected=bool(result.text.strip()),
            vad_probability=vad_probability,
        )

    async def synthesize_speech(
        self,
        *,
        text: str,
        voice: str | None = None,
        language: str | None = None,
        speed: float | None = None,
        turn_id: str | None = None,
    ) -> tuple[bytes, str | None]:
        """Sintetizza testo in byte WAV in memoria rispettando cancellazioni di turno."""
        self._ensure_voice_enabled()
        if self._is_turn_cancelled(turn_id):
            raise JarvisError("Turno vocale interrotto.", code="voice_turn_cancelled", status_code=409)

        effective_speed = speed if speed is not None else self._settings.voice_tts_speed
        tts_lease_id = await self._acquire_voice_lease(
            owner=f"voice_tts:{turn_id or 'tts'}",
            model=f"piper:{voice or self._settings.voice_tts_voice}",
        )
        try:
            result = await self._tts.synthesize(
                SpeechSynthesisRequest(
                    text=text,
                    voice=voice or self._settings.voice_tts_voice,
                    language=language or self._settings.voice_language,
                    speed=max(0.6, min(1.6, float(effective_speed))),
                )
            )
        finally:
            self._release_voice_lease(tts_lease_id, reason="voice_tts_done")

        if self._is_turn_cancelled(turn_id):
            raise JarvisError("Turno vocale interrotto.", code="voice_turn_cancelled", status_code=409)

        wav_bytes = pcm_to_wav_bytes(result.audio)
        return wav_bytes, result.voice

    def get_config(self) -> VoiceConfigResponse:
        piper_dir = self._settings.resolve_piper_models_dir()
        config_path = self._settings.resolve_voice_config_path()
        return VoiceConfigResponse(
            enabled=self._settings.voice_enabled,
            stt_provider=self._settings.voice_stt_provider,
            tts_provider=self._settings.voice_tts_provider,
            vad_provider=self._settings.voice_vad_provider,
            stt_model=self._settings.voice_stt_model,
            stt_compute_type=self._settings.voice_stt_compute_type,
            tts_voice=self._settings.voice_tts_voice,
            tts_speed=self._settings.voice_tts_speed,
            tts_volume=self._settings.voice_tts_volume,
            language=self._settings.voice_language,
            device=self._settings.voice_device,
            mode=self._settings.voice_mode,
            vad_threshold=self._settings.voice_vad_threshold,
            max_audio_seconds=self._settings.voice_max_audio_seconds,
            microphone_device_id=self._settings.voice_microphone_device_id,
            offline_only=self._settings.voice_offline_only,
            installed_voices=list_installed_piper_voices(piper_dir),
            models_dir=str(self._settings.resolve_data_dir() / "voice_models")
            if self._settings.resolve_data_dir() is not None
            else None,
            persisted=config_path is not None and config_path.is_file(),
        )

    async def update_config(self, payload: VoiceConfigUpdateRequest) -> VoiceConfigResponse:
        updates: dict[str, object] = {}
        field_map = {
            "enabled": "voice_enabled",
            "stt_model": "voice_stt_model",
            "tts_voice": "voice_tts_voice",
            "tts_speed": "voice_tts_speed",
            "tts_volume": "voice_tts_volume",
            "language": "voice_language",
            "device": "voice_device",
            "mode": "voice_mode",
            "vad_threshold": "voice_vad_threshold",
            "max_audio_seconds": "voice_max_audio_seconds",
            "microphone_device_id": "voice_microphone_device_id",
            "stt_provider": "voice_stt_provider",
            "tts_provider": "voice_tts_provider",
            "vad_provider": "voice_vad_provider",
        }
        for src, dest in field_map.items():
            value = getattr(payload, src)
            if value is not None:
                updates[dest] = value

        # Quando si attiva la voce senza aver scelto provider reali, imposta i default V3 locali.
        enabling = updates.get("voice_enabled") is True
        if enabling:
            if "voice_stt_provider" not in updates and self._settings.voice_stt_provider == "disabled":
                updates["voice_stt_provider"] = "faster_whisper"
            if "voice_tts_provider" not in updates and self._settings.voice_tts_provider == "disabled":
                updates["voice_tts_provider"] = "piper"
            if "voice_vad_provider" not in updates and self._settings.voice_vad_provider == "disabled":
                updates["voice_vad_provider"] = "silero_vad"

        if updates:
            try:
                new_settings = self._settings.model_copy(update=updates)
            except Exception as exc:
                raise JarvisError(
                    "Parametri di configurazione vocale non validi.",
                    code="voice_invalid_config",
                    status_code=422,
                ) from exc

            # Evita di ricaricare inutilmente Whisper/Piper/VAD se cambiano solo preferenze leggere.
            heavy_keys = {
                "voice_enabled",
                "voice_stt_provider",
                "voice_tts_provider",
                "voice_vad_provider",
                "voice_stt_model",
                "voice_tts_voice",
                "voice_device",
                "voice_vad_threshold",
            }
            needs_reload = any(k in heavy_keys for k in updates)
            if needs_reload:
                await self.aclose()
                self._settings = new_settings
                self._build_components()
            else:
                self._settings = new_settings

            config_path = self._settings.resolve_voice_config_path()
            existing_voice_json = load_persisted_voice_config(config_path)
            persisted_payload: dict[str, object] = {
                **existing_voice_json,
                "enabled": self._settings.voice_enabled,
                "stt_provider": self._settings.voice_stt_provider,
                "tts_provider": self._settings.voice_tts_provider,
                "vad_provider": self._settings.voice_vad_provider,
                "stt_model": self._settings.voice_stt_model,
                "tts_voice": self._settings.voice_tts_voice,
                "tts_speed": self._settings.voice_tts_speed,
                "tts_volume": self._settings.voice_tts_volume,
                "language": self._settings.voice_language,
                "device": self._settings.voice_device,
                "mode": self._settings.voice_mode,
                "vad_threshold": self._settings.voice_vad_threshold,
                "max_audio_seconds": self._settings.voice_max_audio_seconds,
                "microphone_device_id": self._settings.voice_microphone_device_id,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            if config_path is not None:
                save_persisted_voice_config(config_path, persisted_payload)
            if callable(self._on_config_saved):
                try:
                    self._on_config_saved(persisted_payload)
                except Exception:
                    pass

        return self.get_config()

    async def sync_from_app_settings(self, saved: dict[str, object], patch: dict[str, object]) -> None:
        """Allinea i provider vocali e ``voice.json`` dopo una modifica su ``/api/v1/settings``."""
        voice_keys = {
            "voice",
            "voice_language",
            "voice_mode",
            "tts_voice",
            "tts_speed",
            "tts_volume",
            "microphone_device_id",
            "voice_max_audio_seconds",
            "vad_threshold",
            "voice_engine",
            "wake_word",
            "microphone",
            "push_to_talk",
        }
        if not any(k in patch for k in voice_keys):
            return

        updates: dict[str, object] = {}
        if "voice" in patch and isinstance(saved.get("voice"), bool):
            updates["voice_enabled"] = saved["voice"]
        if "voice_mode" in patch and saved.get("voice_mode") in {"push_to_talk", "wake_word", "continuous"}:
            updates["voice_mode"] = saved["voice_mode"]
        for flat_src, settings_dst in (
            ("voice_language", "voice_language"),
            ("tts_voice", "voice_tts_voice"),
            ("tts_speed", "voice_tts_speed"),
            ("tts_volume", "voice_tts_volume"),
            ("microphone_device_id", "voice_microphone_device_id"),
            ("voice_max_audio_seconds", "voice_max_audio_seconds"),
            ("vad_threshold", "voice_vad_threshold"),
        ):
            if flat_src in patch and saved.get(flat_src) is not None:
                updates[settings_dst] = saved[flat_src]
        ve_patch = patch.get("voice_engine")
        ve_saved = saved.get("voice_engine")
        if isinstance(ve_patch, dict) and isinstance(ve_saved, dict):
            for src_k, dst_k in (
                ("stt_provider", "voice_stt_provider"),
                ("tts_provider", "voice_tts_provider"),
                ("vad_provider", "voice_vad_provider"),
                ("stt_model", "voice_stt_model"),
                ("device", "voice_device"),
            ):
                if src_k in ve_patch and ve_saved.get(src_k):
                    updates[dst_k] = ve_saved[src_k]

        if updates:
            try:
                new_settings = self._settings.model_copy(update=updates)
            except Exception:
                new_settings = self._settings
            heavy_keys = {
                "voice_enabled",
                "voice_stt_provider",
                "voice_tts_provider",
                "voice_vad_provider",
                "voice_stt_model",
                "voice_tts_voice",
                "voice_device",
                "voice_vad_threshold",
            }
            if any(k in heavy_keys for k in updates):
                await self.aclose()
                self._settings = new_settings
                self._build_components()
            else:
                self._settings = new_settings

        config_path = self._settings.resolve_voice_config_path()
        if config_path is not None:
            existing_voice_json = load_persisted_voice_config(config_path)
            payload: dict[str, object] = {
                **existing_voice_json,
                "enabled": self._settings.voice_enabled,
                "stt_provider": self._settings.voice_stt_provider,
                "tts_provider": self._settings.voice_tts_provider,
                "vad_provider": self._settings.voice_vad_provider,
                "stt_model": self._settings.voice_stt_model,
                "tts_voice": self._settings.voice_tts_voice,
                "tts_speed": self._settings.voice_tts_speed,
                "tts_volume": self._settings.voice_tts_volume,
                "language": self._settings.voice_language,
                "device": self._settings.voice_device,
                "mode": self._settings.voice_mode,
                "vad_threshold": self._settings.voice_vad_threshold,
                "max_audio_seconds": self._settings.voice_max_audio_seconds,
                "microphone_device_id": self._settings.voice_microphone_device_id,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            if isinstance(saved.get("microphone"), bool):
                payload["microphone"] = saved["microphone"]
            if isinstance(saved.get("push_to_talk"), bool):
                payload["push_to_talk"] = saved["push_to_talk"]
            if isinstance(saved.get("wake_word"), bool):
                payload["wake_word"] = saved["wake_word"]
            save_persisted_voice_config(config_path, payload)

    def list_models(self) -> VoiceCatalogResponse:
        whisper_dir = self._settings.resolve_whisper_models_dir()
        piper_dir = self._settings.resolve_piper_models_dir()
        vad_path = self._settings.resolve_vad_model_path()
        data_dir = self._settings.resolve_data_dir()
        wakeword_dir = (data_dir / "voice_models" / "wakeword") if data_dir is not None else None
        items = [
            VoiceModelInfo(
                kind=spec.kind,
                name=spec.name,
                label=spec.label,
                size_label=spec.size_label,
                language=spec.language,
                description=spec.description,
                installed=is_model_installed(
                    spec,
                    whisper_dir=whisper_dir,
                    piper_dir=piper_dir,
                    vad_path=vad_path,
                    wakeword_dir=wakeword_dir,
                ),
            )
            for spec in VOICE_MODEL_CATALOG
        ]
        return VoiceCatalogResponse(
            models_dir=str(data_dir / "voice_models") if data_dir is not None else None,
            models=items,
        )

    async def install_model(
        self, kind: Literal["stt", "tts", "vad", "wakeword"], name: str
    ) -> VoiceModelInstallResponse:
        spec = find_model_spec(kind, name)
        if spec is None:
            raise JarvisError(
                f"Modello '{name}' ({kind}) non presente nel catalogo locale supportato.",
                code="voice_model_unknown",
                status_code=404,
            )

        whisper_dir = self._settings.resolve_whisper_models_dir()
        piper_dir = self._settings.resolve_piper_models_dir()
        vad_path = self._settings.resolve_vad_model_path()
        data_dir = self._settings.resolve_data_dir()
        wakeword_dir = (data_dir / "voice_models" / "wakeword") if data_dir is not None else None
        if whisper_dir is None or piper_dir is None or vad_path is None:
            raise JarvisError(
                "Cartella dati locale non configurata (imposta JARVIS_DATA_DIR o usa l'app desktop).",
                code="voice_data_dir_missing",
                status_code=503,
            )

        await install_voice_model(
            spec,
            whisper_dir=whisper_dir,
            piper_dir=piper_dir,
            vad_path=vad_path,
            wakeword_dir=wakeword_dir,
        )
        return VoiceModelInstallResponse(
            kind=spec.kind,
            name=spec.name,
            installed=True,
            message=f"Modello '{spec.label}' installato in locale. Ora funziona offline.",
        )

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
