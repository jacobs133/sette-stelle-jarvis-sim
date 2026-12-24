"""Endpoint conversazionali v1.

- ``POST /api/v1/chat`` restituisce risposta JSON strutturata completa.
- ``POST /api/v1/chat/stream`` mantiene piena compatibilità con l'HTTP Adapter
  già presente nel frontend. In Fase 1 restituisce la risposta completa in un
  unico blocco ``text/plain`` (header ``X-Jarvis-Streamed: false``). Lo
  streaming incrementale token-per-token (SSE) è previsto nella Fase 2.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app.schemas.chat import ChatRequest, ChatResponse
from app.services.chat import ChatService

router = APIRouter(tags=["chat"])


def _get_chat_service(request: Request) -> ChatService:
    return request.app.state.chat_service


@router.post("/chat", response_model=ChatResponse)
async def post_chat(payload: ChatRequest, request: Request) -> ChatResponse:
    """Inoltra un messaggio al modello locale e restituisce la risposta JSON."""
    service = _get_chat_service(request)
    return await service.send_message(payload)


@router.post("/chat/stream")
async def post_chat_stream_compat(payload: ChatRequest, request: Request) -> Response:
    """Endpoint compatibile con ``HttpAdapter.stream()`` del frontend esistente.

    Nota: in Fase 1 non viene simulato streaming fittizio; la risposta viene
    restituita completa in blocco unico ``text/plain`` UTF-8 e segnalata con
    l'header ``X-Jarvis-Streamed: false``.
    """
    service = _get_chat_service(request)
    result = await service.send_message(payload)
    return Response(
        content=result.reply,
        media_type="text/plain; charset=utf-8",
        headers={
            "X-Jarvis-Conversation-Id": result.conversation_id,
            "X-Jarvis-Message-Id": result.message_id,
            "X-Jarvis-Provider": result.provider,
            "X-Jarvis-Model": result.model,
            "X-Jarvis-Streamed": "false",
        },
    )
