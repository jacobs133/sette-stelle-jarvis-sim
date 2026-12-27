"""Schemi Pydantic per lo stato dell'infrastruttura vocale."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.voice.base import VoiceComponentStatus, VoiceMode, VoiceSystemStatus


class VoiceComponentHealthResponse(BaseModel):
    """Stato strutturato di un singolo provider vocale (STT, TTS o VAD)."""

    model_config = ConfigDict(extra="forbid")

    provider: str
    status: VoiceComponentStatus
    configured: bool = False
    initialized: bool = False
    available: bool = False
    capabilities: list[str] = Field(default_factory=list)
    message: str
    error_code: str | None = None


class VoiceHealthResponse(BaseModel):
    """Risposta strutturata di ``GET /api/v1/voice/health``."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    status: VoiceSystemStatus
    mode: VoiceMode
    language: str
    device: str
    sample_rate: int
    channels: int
    max_session_seconds: int
    max_audio_seconds: int
    capabilities: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    stt: VoiceComponentHealthResponse
    tts: VoiceComponentHealthResponse
    vad: VoiceComponentHealthResponse
    checked_at: datetime


class VoiceTranscribeResponse(BaseModel):
    """Esito della trascrizione locale in memoria (`POST /api/v1/voice/transcribe`)."""

    model_config = ConfigDict(extra="forbid")

    text: str
    provider: str
    language: str | None = None
    duration_ms: int = 0
    turn_id: str | None = None
    speech_detected: bool = True
    vad_probability: float | None = None


class VoiceSpeakRequest(BaseModel):
    """Richiesta di sintesi vocale locale (`POST /api/v1/voice/speak`)."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=4000)
    voice: str | None = Field(default=None, max_length=120)
    language: str | None = Field(default=None, max_length=16)
    speed: float | None = Field(default=None, ge=0.6, le=1.6)
    turn_id: str | None = Field(default=None, max_length=128)


class VoiceInterruptRequest(BaseModel):
    """Richiesta di interruzione immediata di STT/TTS attivi."""

    model_config = ConfigDict(extra="forbid")

    turn_id: str | None = Field(default=None, max_length=128)


class VoiceInterruptResponse(BaseModel):
    """Esito dell'interruzione del turno vocale."""

    model_config = ConfigDict(extra="forbid")

    interrupted: bool
    turn_id: str | None = None


class VoiceConfigResponse(BaseModel):
    """Configurazione vocale attiva (persistita in `%LOCALAPPDATA%\\JARVIS\\settings\\voice.json`)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    stt_provider: str
    tts_provider: str
    vad_provider: str
    stt_model: str
    stt_compute_type: str
    tts_voice: str
    tts_speed: float = 1.0
    tts_volume: float = 1.0
    language: str
    device: str
    mode: VoiceMode = "push_to_talk"
    vad_threshold: float
    max_audio_seconds: int = 30
    microphone_device_id: str = ""
    offline_only: bool
    installed_voices: list[str] = Field(default_factory=list)
    models_dir: str | None = None
    persisted: bool = False


class VoiceConfigUpdateRequest(BaseModel):
    """Aggiornamento parziale della configurazione vocale locale."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    stt_model: str | None = Field(default=None, min_length=1, max_length=120)
    tts_voice: str | None = Field(default=None, min_length=1, max_length=120)
    tts_speed: float | None = Field(default=None, ge=0.6, le=1.6)
    tts_volume: float | None = Field(default=None, ge=0.0, le=1.0)
    language: str | None = Field(default=None, min_length=2, max_length=16)
    device: str | None = Field(default=None, pattern=r"^(cpu|cuda|auto)$")
    mode: VoiceMode | None = None
    vad_threshold: float | None = Field(default=None, ge=0.05, le=0.95)
    max_audio_seconds: int | None = Field(default=None, ge=5, le=300)
    microphone_device_id: str | None = Field(default=None, max_length=256)
    stt_provider: str | None = Field(default=None, min_length=1, max_length=64)
    tts_provider: str | None = Field(default=None, min_length=1, max_length=64)
    vad_provider: str | None = Field(default=None, min_length=1, max_length=64)


class VoiceModelInfo(BaseModel):
    """Voce del catalogo locale dei modelli STT/TTS/VAD."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    name: str
    label: str
    size_label: str
    language: str
    description: str
    installed: bool


class VoiceCatalogResponse(BaseModel):
    """Catalogo e stato installazione locale dei modelli vocali."""

    model_config = ConfigDict(extra="forbid")

    models_dir: str | None = None
    models: list[VoiceModelInfo] = Field(default_factory=list)


class VoiceModelInstallRequest(BaseModel):
    """Richiesta esplicita utente di scaricare una tantum un modello vocale locale."""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(pattern=r"^(stt|tts|vad|wakeword)$")
    name: str = Field(min_length=1, max_length=120)


class VoiceModelInstallResponse(BaseModel):
    """Esito del download locale del modello vocale."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    name: str
    installed: bool
    message: str
