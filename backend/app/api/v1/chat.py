"""Endpoint conversazionali v1.

- ``POST /api/v1/chat`` restituisce risposta JSON strutturata completa.
- ``POST /api/v1/chat/stream`` inoltra lo streaming reale token-per-token dal
  provider locale in ``text/plain; charset=utf-8`` mantenendo piena
  compatibilità con ``HttpAdapter.stream()`` del frontend esistente.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.errors import JarvisError, ProviderResponseError
from app.observability.tracing import bind_trace_context, get_trace_store, record_trace_event
from app.routing.base import TASK_CATEGORY_LABELS
from app.schemas.chat import ChatRequest, ChatResponse
from app.services.chat import ChatService

router = APIRouter(tags=["chat"])


def _get_chat_service(request: Request) -> ChatService:
    return request.app.state.chat_service


def _resolve_request_id(request: Request) -> str:
    rid = getattr(request.state, "request_id", None) or request.headers.get("X-Request-Id")
    return str(rid).strip() if rid else ""


@router.post("/chat", response_model=ChatResponse)
async def post_chat(payload: ChatRequest, request: Request) -> ChatResponse:
    """Inoltra un messaggio al modello locale e restituisce la risposta JSON."""
    service = _get_chat_service(request)
    store = getattr(request.app.state, "trace_store", None) or get_trace_store()
    rid = store.start_trace(
        request_id=_resolve_request_id(request) or None,
        conversation_id=payload.conversation_id,
        channel=payload.input_mode or "chat",
        user_text=payload.message,
    )
    with bind_trace_context(request_id=rid):
        try:
            resp = await service.send_message(payload)
            if resp.routing is not None:
                record_trace_event(
                    event_type="intent_recognized",
                    component="router",
                    summary=f"Categoria: {resp.routing.task_category}",
                    data={
                        "category": resp.routing.task_category,
                        "complexity": resp.routing.complexity,
                    },
                )
            record_trace_event(
                event_type="model_selected",
                component="router",
                summary=f"Modello selezionato: {resp.model}",
                data={"model": resp.model, "provider": resp.provider},
            )
            record_trace_event(
                event_type="final_status",
                component="chat",
                status="succeeded",
                summary="Risposta completata",
                data={"final_status": "succeeded", "conversation_id": resp.conversation_id},
            )
            return resp
        except Exception as exc:
            record_trace_event(
                event_type="final_status",
                component="chat",
                status="failed",
                summary=f"Errore richiesta chat: {exc.__class__.__name__}",
                data={"final_status": "failed", "error": str(exc)[:240]},
            )
            raise


@router.post("/chat/stream")
async def post_chat_stream(payload: ChatRequest, request: Request) -> StreamingResponse:
    """Inoltra in streaming reale la risposta del modello locale al client.

    Legge il primo chunk prima di inviare HTTP 200 così da restituire errori
    JSON coerenti (404/502/503/504) se Ollama non è pronto o fallisce subito.
    Alla chiusura della connessione client chiude l'iteratore sottostante per
    interrompere realmente la generazione lato Ollama.
    """
    service = _get_chat_service(request)
    store = getattr(request.app.state, "trace_store", None) or get_trace_store()
    rid = store.start_trace(
        request_id=_resolve_request_id(request) or None,
        conversation_id=payload.conversation_id,
        channel=payload.input_mode or "chat_stream",
        user_text=payload.message,
    )
    with bind_trace_context(request_id=rid):
        chat_stream = await service.stream_message(payload)
        if chat_stream.routing is not None:
            record_trace_event(
                event_type="intent_recognized",
                component="router",
                summary=f"Categoria: {chat_stream.routing.classification.category}",
                data={
                    "category": chat_stream.routing.classification.category,
                    "complexity": chat_stream.routing.classification.complexity,
                    "requires_vision": getattr(chat_stream.routing.classification, "requires_vision", False),
                },
            )
        record_trace_event(
            event_type="model_selected",
            component="router",
            summary=f"Modello selezionato: {chat_stream.model}",
            data={"model": chat_stream.model, "provider": chat_stream.provider},
        )

        try:
            first_chunk = await chat_stream.stream.__anext__()
        except StopAsyncIteration as exc:
            await chat_stream.aclose()
            record_trace_event(
                event_type="final_status",
                component="chat_stream",
                status="failed",
                summary="Risposta stream vuota",
                data={"final_status": "failed", "error": "empty_stream_response"},
            )
            raise ProviderResponseError(
                "Il provider locale ha restituito una risposta vuota.",
                code="empty_stream_response",
            ) from exc
        except BaseException as exc:
            await chat_stream.aclose()
            record_trace_event(
                event_type="final_status",
                component="chat_stream",
                status="failed",
                summary=f"Errore avvio stream: {exc.__class__.__name__}",
                data={"final_status": "failed", "error": str(exc)[:240]},
            )
            raise

    async def _body() -> AsyncIterator[str]:
        final_state = "succeeded"
        final_err: str | None = None
        with bind_trace_context(request_id=rid):
            try:
                yield first_chunk
                async for chunk in chat_stream.stream:
                    if await request.is_disconnected():
                        final_state = "cancelled"
                        break
                    yield chunk
            except (asyncio.CancelledError, GeneratorExit):
                final_state = "cancelled"
                raise
            except JarvisError as exc:
                final_state = "failed"
                final_err = str(exc)[:240]
                return
            finally:
                await chat_stream.aclose()
                record_trace_event(
                    event_type="final_status",
                    component="chat_stream",
                    status=final_state,
                    summary=f"Stream terminato ({final_state})",
                    data={"final_status": final_state, "error": final_err, "conversation_id": chat_stream.conversation_id},
                )

    headers = {
        "X-Request-Id": rid,
        "X-Jarvis-Conversation-Id": chat_stream.conversation_id,
        "X-Jarvis-Message-Id": chat_stream.message_id,
        "X-Jarvis-Provider": chat_stream.provider,
        "X-Jarvis-Model": chat_stream.model,
        "X-Jarvis-Streamed": "true",
        "X-Jarvis-Memory-Count": str(max(0, chat_stream.memory_count)),
        "X-Jarvis-Context-Mode": chat_stream.context_mode,
        "X-Jarvis-Chunks-Total": str(max(1, chat_stream.chunks_total)),
        "X-Jarvis-Chunks-Sent": str(max(1, chat_stream.chunks_sent)),
        "X-Jarvis-Message-Saved": "true" if chat_stream.message_saved else "false",
        "X-Accel-Buffering": "no",
        "Cache-Control": "no-store",
    }
    if chat_stream.routing is not None:
        cat = chat_stream.routing.classification.category
        label = TASK_CATEGORY_LABELS.get(cat, cat)
        reason = (
            chat_stream.fallback_reason
            if (chat_stream.fallback_used and chat_stream.fallback_reason)
            else chat_stream.routing.reason
        )
        headers["X-Jarvis-Router-Mode"] = chat_stream.routing.mode
        headers["X-Jarvis-Router-Task"] = cat
        headers["X-Jarvis-Router-Task-Label"] = quote(label, safe="")
        headers["X-Jarvis-Router-Reason"] = quote(reason[:320], safe="")
        headers["X-Jarvis-Router-Fallback"] = "true" if chat_stream.fallback_used else "false"
        headers["X-Jarvis-Router-Time-Ms"] = str(chat_stream.routing.selection_time_ms)

    return StreamingResponse(
        _body(),
        media_type="text/plain; charset=utf-8",
        headers=headers,
    )
