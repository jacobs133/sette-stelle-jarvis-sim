"""Endpoint di verifica reale dello stato del sottosistema vocale (Fase V2)."""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.voice.schemas import VoiceHealthResponse
from app.voice.service import VoiceService

router = APIRouter(tags=["voice"])


def _get_voice_service(request: Request) -> VoiceService:
    return request.app.state.voice_service


@router.get("/voice/health", response_model=VoiceHealthResponse)
async def get_voice_health(request: Request) -> VoiceHealthResponse:
    """Restituisce stato reale di STT, TTS, VAD e configurazione vocale locale."""
    service = _get_voice_service(request)
    return await service.check_health()
