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
