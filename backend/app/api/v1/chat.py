"""Endpoint conversazionali v1.

- ``POST /api/v1/chat`` restituisce risposta JSON strutturata completa.
- ``POST /api/v1/chat/stream`` inoltra lo streaming reale token-per-token dal
  provider locale in ``text/plain; charset=utf-8`` mantenendo piena
  compatibilità con ``HttpAdapter.stream()`` del frontend esistente.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.errors import JarvisError, ProviderResponseError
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
async def post_chat_stream(payload: ChatRequest, request: Request) -> StreamingResponse:
    """Inoltra in streaming reale la risposta del modello locale al client.

    Legge il primo chunk prima di inviare HTTP 200 così da restituire errori
    JSON coerenti (404/502/503/504) se Ollama non è pronto o fallisce subito.
    Alla chiusura della connessione client chiude l'iteratore sottostante per
    interrompere realmente la generazione lato Ollama.
    """
    service = _get_chat_service(request)
    chat_stream = await service.stream_message(payload)

    try:
        first_chunk = await chat_stream.stream.__anext__()
    except StopAsyncIteration as exc:
        await chat_stream.aclose()
        raise ProviderResponseError(
            "Il provider locale ha restituito una risposta vuota.",
            code="empty_stream_response",
        ) from exc
    except BaseException:
        await chat_stream.aclose()
        raise

    async def _body() -> AsyncIterator[str]:
        try:
            yield first_chunk
            async for chunk in chat_stream.stream:
                if await request.is_disconnected():
                    break
                yield chunk
        except (asyncio.CancelledError, GeneratorExit):
            raise
        except JarvisError:
            # Gli header HTTP 200 sono già stati inviati: chiude il flusso senza
            # esporre stack trace interni (errore già registrato nei log metadati).
            return
        finally:
            await chat_stream.aclose()

    return StreamingResponse(
        _body(),
        media_type="text/plain; charset=utf-8",
        headers={
            "X-Jarvis-Conversation-Id": chat_stream.conversation_id,
            "X-Jarvis-Message-Id": chat_stream.message_id,
            "X-Jarvis-Provider": chat_stream.provider,
            "X-Jarvis-Model": chat_stream.model,
            "X-Jarvis-Streamed": "true",
            "X-Accel-Buffering": "no",
            "Cache-Control": "no-store",
        },
    )
