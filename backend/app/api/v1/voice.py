"""Endpoint REST locali del sottosistema vocale (V2 + V3 Push-to-Talk)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from app.voice.schemas import (
    VoiceCatalogResponse,
    VoiceConfigResponse,
    VoiceConfigUpdateRequest,
    VoiceHealthResponse,
    VoiceInterruptRequest,
    VoiceInterruptResponse,
    VoiceModelInstallRequest,
    VoiceModelInstallResponse,
    VoiceSpeakRequest,
    VoiceTranscribeResponse,
)
from app.voice.service import VoiceService

router = APIRouter(tags=["voice"])


def _get_voice_service(request: Request) -> VoiceService:
    return request.app.state.voice_service


@router.get("/voice/health", response_model=VoiceHealthResponse)
async def get_voice_health(request: Request) -> VoiceHealthResponse:
    """Restituisce stato reale di STT, TTS, VAD e configurazione vocale locale."""
    service = _get_voice_service(request)
    return await service.check_health()


@router.post("/voice/transcribe", response_model=VoiceTranscribeResponse)
async def transcribe_audio(
    request: Request,
    sample_rate: int = Query(default=16000, ge=8000, le=48000),
    channels: int = Query(default=1, ge=1, le=2),
    language: str | None = Query(default=None, min_length=2, max_length=16),
    turn_id: str | None = Query(default=None, max_length=128),
) -> VoiceTranscribeResponse:
    """Trascrive audio PCM signed 16-bit LE inviato come body binario in memoria."""
    service = _get_voice_service(request)
    pcm_bytes = await request.body()
    header_turn = request.headers.get("X-Jarvis-Turn-Id")
    return await service.transcribe_pcm(
        pcm_bytes=pcm_bytes,
        sample_rate=sample_rate,
        channels=channels,
        language=language,
        turn_id=turn_id or header_turn,
    )


@router.post("/voice/speak")
async def synthesize_speech(request: Request, payload: VoiceSpeakRequest) -> Response:
    """Sintetizza testo in byte WAV in memoria per riproduzione progressiva Web Audio."""
    service = _get_voice_service(request)
    header_turn = request.headers.get("X-Jarvis-Turn-Id")
    resolved_turn = payload.turn_id or header_turn
    wav_bytes, voice_used = await service.synthesize_speech(
        text=payload.text,
        voice=payload.voice,
        language=payload.language,
        speed=payload.speed,
        turn_id=resolved_turn,
    )
    headers: dict[str, str] = {"Cache-Control": "no-store"}
    if voice_used:
        headers["X-Jarvis-Voice"] = voice_used
    if resolved_turn:
        headers["X-Jarvis-Turn-Id"] = resolved_turn
    return Response(content=wav_bytes, media_type="audio/wav", headers=headers)


@router.post("/voice/interrupt", response_model=VoiceInterruptResponse)
async def interrupt_voice(
    request: Request,
    payload: VoiceInterruptRequest | None = None,
) -> VoiceInterruptResponse:
    """Interrompe immediatamente l'attività vocale (STT/TTS) del turno corrente."""
    service = _get_voice_service(request)
    turn_id = payload.turn_id if payload is not None else request.headers.get("X-Jarvis-Turn-Id")
    return await service.interrupt(turn_id=turn_id)


@router.get("/voice/config", response_model=VoiceConfigResponse)
async def get_voice_config(request: Request) -> VoiceConfigResponse:
    """Restituisce configurazione vocale corrente e voci Piper installate localmente."""
    return _get_voice_service(request).get_config()


@router.post("/voice/config", response_model=VoiceConfigResponse)
async def update_voice_config(
    request: Request,
    payload: VoiceConfigUpdateRequest,
) -> VoiceConfigResponse:
    """Aggiorna e persiste la configurazione vocale locale ricaricando i provider."""
    return await _get_voice_service(request).update_config(payload)


@router.get("/voice/models", response_model=VoiceCatalogResponse)
async def list_voice_models(request: Request) -> VoiceCatalogResponse:
    """Elenca i modelli vocali supportati e indica quali sono già presenti in locale."""
    return _get_voice_service(request).list_models()


@router.post("/voice/models/install", response_model=VoiceModelInstallResponse)
async def install_voice_model_endpoint(
    request: Request,
    payload: VoiceModelInstallRequest,
) -> VoiceModelInstallResponse:
    """Scarica esplicitamente una tantum un modello vocale nella cartella locale."""
    kind: Literal["stt", "tts", "vad"] = payload.kind  # type: ignore[assignment]
    return await _get_voice_service(request).install_model(kind, payload.name)
