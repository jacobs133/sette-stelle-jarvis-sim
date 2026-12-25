"""Servizio conversazionale di Fase 1 (senza persistenza SQLite).

Coordina la validazione della conversazione, la composizione dei messaggi con
ruoli (``system``, ``user``, ``assistant``) e la delega al ``ModelProvider``.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timezone

from app.config import Settings
from app.errors import InvalidRequestError, JarvisError
from app.memory.base import (
    MemoryContext,
    MemoryManager,
    MemoryRetrievalRequest,
    MemoryTurnEvent,
    NoOpMemoryManager,
)
from app.providers.base import GenerationRequest, ModelProvider, ProviderMessage
from app.schemas.chat import ChatRequest, ChatResponse

logger = logging.getLogger("jarvis.chat")

DEFAULT_SYSTEM_PROMPT = (
    "Sei JARVIS, un assistente personale privato e locale. "
    "Rispondi in italiano in modo chiaro, preciso e diretto. "
    "In questa fase puoi soltanto conversare: non hai accesso a file, comandi di sistema "
    "o Internet e devi dichiararlo esplicitamente se ti viene richiesto."
)


@dataclass(slots=True)
class ChatStream:
    """Flusso conversazionale riutilizzabile da HTTP streaming e futuro TTS."""

    conversation_id: str
    message_id: str
    provider: str
    model: str
    stream: AsyncIterator[str]

    async def aclose(self) -> None:
        """Chiude in modo pulito il flusso sottostante interrompendo il provider."""
        close_fn = getattr(self.stream, "aclose", None)
        if callable(close_fn):
            await close_fn()


class ChatService:
    """Orchestra il primo ciclo conversazionale in modo indipendente da Ollama e dallo storage."""

    def __init__(
        self,
        *,
        provider: ModelProvider,
        settings: Settings,
        memory_manager: MemoryManager | None = None,
    ) -> None:
        self._provider = provider
        self._settings = settings
        self._memory: MemoryManager = memory_manager or NoOpMemoryManager()

    def _resolve_model_label(self, request: ChatRequest) -> str:
        if request.model and self._settings.allow_model_override:
            return request.model
        configured = getattr(self._provider, "default_model", None)
        if isinstance(configured, str) and configured.strip():
            return configured.strip()
        return self._settings.ollama_model

    def _build_generation_request(
        self,
        request: ChatRequest,
        conversation_id: str,
        memory_context: MemoryContext | None = None,
    ) -> GenerationRequest:
        if len(request.message) > self._settings.max_message_chars:
            raise InvalidRequestError(
                f"Il messaggio supera la lunghezza massima consentita ({self._settings.max_message_chars} caratteri).",
                code="message_too_long",
            )
        if len(request.history) > self._settings.max_history_messages:
            raise InvalidRequestError(
                f"La cronologia inviata supera il limite massimo ({self._settings.max_history_messages} messaggi).",
                code="history_too_long",
            )
        if request.model and not self._settings.allow_model_override:
            raise InvalidRequestError(
                "La selezione manuale del modello per singola richiesta è disabilitata nella configurazione del server.",
                code="model_override_disabled",
            )

        messages: list[ProviderMessage] = []
        has_system = any(item.role == "system" for item in request.history)
        if not has_system:
            messages.append(ProviderMessage(role="system", content=DEFAULT_SYSTEM_PROMPT))

        memory_block = memory_context.format_for_prompt() if memory_context else ""
        if memory_block:
            messages.append(ProviderMessage(role="system", content=memory_block))

        total_chars = len(memory_block)
        for item in request.history:
            total_chars += len(item.content)
            messages.append(ProviderMessage(role=item.role, content=item.content))

        total_chars += len(request.message)
        if total_chars > self._settings.max_total_context_chars:
            raise InvalidRequestError(
                f"Il contesto totale supera il limite consentito ({self._settings.max_total_context_chars} caratteri).",
                code="context_too_large",
            )

        messages.append(ProviderMessage(role="user", content=request.message))
        return GenerationRequest(
            messages=messages,
            model=request.model if self._settings.allow_model_override else None,
            conversation_id=conversation_id,
        )

    async def send_message(self, request: ChatRequest) -> ChatResponse:
        """Esegue una richiesta completa (non-streaming) verso il provider locale."""
        conversation_id = request.conversation_id or str(uuid.uuid4())
        user_message_id = str(uuid.uuid4())
        assistant_message_id = str(uuid.uuid4())

        # Recupero contestuale predisposto per il Personal Memory System (no-op in Fase 1).
        memory_context = await self._memory.retrieve_context(
            MemoryRetrievalRequest(
                conversation_id=conversation_id,
                query=request.message,
                project_id=request.project_id,
                include_sensitive=False,
            )
        )

        gen_request = self._build_generation_request(request, conversation_id, memory_context)
        result = await self._provider.generate(gen_request)

        # Ingestione futura del turno completato (no-op in Fase 1: nessuna persistenza).
        await self._memory.record_turn(
            MemoryTurnEvent(
                conversation_id=conversation_id,
                user_message_id=user_message_id,
                user_content=request.message,
                assistant_message_id=assistant_message_id,
                assistant_content=result.text,
                occurred_at=datetime.now(timezone.utc),
                project_id=request.project_id,
                provider=result.provider,
                model=result.model,
            )
        )

        # Log esclusivamente metadati tecnici: nessun prompt o testo di risposta.
        logger.info(
            "Risposta generata dal provider locale",
            extra={
                "event": "chat_completed",
                "conversation_id": conversation_id,
                "message_id": assistant_message_id,
                "provider": result.provider,
                "model": result.model,
                "duration_ms": result.duration_ms,
            },
        )

        return ChatResponse(
            conversation_id=conversation_id,
            message_id=assistant_message_id,
            role="assistant",
            reply=result.text,
            provider=result.provider,
            model=result.model,
            duration_ms=result.duration_ms,
            streamed=False,
        )

    async def stream_message(
        self,
        request: ChatRequest,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> ChatStream:
        """Apre un flusso incrementale reale riutilizzabile da HTTP e futuro TTS."""
        conversation_id = request.conversation_id or str(uuid.uuid4())
        user_message_id = str(uuid.uuid4())
        assistant_message_id = str(uuid.uuid4())
        model_label = self._resolve_model_label(request)

        # Valida subito la richiesta prima di interrogare memoria o provider.
        gen_request = self._build_generation_request(request, conversation_id)

        memory_context = await self._memory.retrieve_context(
            MemoryRetrievalRequest(
                conversation_id=conversation_id,
                query=request.message,
                project_id=request.project_id,
                include_sensitive=False,
            )
        )
        if memory_context.items or memory_context.is_recall_query:
            gen_request = self._build_generation_request(request, conversation_id, memory_context)

        started = time.perf_counter()
        provider_iter = self._provider.stream(gen_request)

        logger.info(
            "Avvio streaming dal provider locale",
            extra={
                "event": "chat_stream_started",
                "conversation_id": conversation_id,
                "message_id": assistant_message_id,
                "provider": self._provider.name,
                "model": model_label,
            },
        )

        async def _iter_chunks() -> AsyncIterator[str]:
            collected: list[str] = []
            completed = False
            cancelled = False

            try:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        break
                    try:
                        chunk = await provider_iter.__anext__()
                    except StopAsyncIteration:
                        break
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        break
                    if not chunk:
                        continue
                    collected.append(chunk)
                    yield chunk

                if not cancelled:
                    completed = True
            except (asyncio.CancelledError, GeneratorExit):
                cancelled = True
                raise
            except JarvisError as exc:
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                logger.warning(
                    "Errore durante lo streaming dal provider locale",
                    extra={
                        "event": "chat_stream_error",
                        "conversation_id": conversation_id,
                        "message_id": assistant_message_id,
                        "provider": self._provider.name,
                        "model": model_label,
                        "duration_ms": elapsed_ms,
                        "error_code": exc.code,
                    },
                )
                raise
            finally:
                close_fn = getattr(provider_iter, "aclose", None)
                if callable(close_fn):
                    await close_fn()

                if cancelled:
                    elapsed_ms = int((time.perf_counter() - started) * 1000)
                    logger.info(
                        "Streaming interrotto",
                        extra={
                            "event": "chat_stream_cancelled",
                            "conversation_id": conversation_id,
                            "message_id": assistant_message_id,
                            "provider": self._provider.name,
                            "model": model_label,
                            "duration_ms": elapsed_ms,
                        },
                    )

            if completed and collected:
                full_reply = "".join(collected)
                await self._memory.record_turn(
                    MemoryTurnEvent(
                        conversation_id=conversation_id,
                        user_message_id=user_message_id,
                        user_content=request.message,
                        assistant_message_id=assistant_message_id,
                        assistant_content=full_reply,
                        occurred_at=datetime.now(timezone.utc),
                        project_id=request.project_id,
                        provider=self._provider.name,
                        model=model_label,
                    )
                )
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                logger.info(
                    "Streaming completato dal provider locale",
                    extra={
                        "event": "chat_stream_completed",
                        "conversation_id": conversation_id,
                        "message_id": assistant_message_id,
                        "provider": self._provider.name,
                        "model": model_label,
                        "duration_ms": elapsed_ms,
                    },
                )

        return ChatStream(
            conversation_id=conversation_id,
            message_id=assistant_message_id,
            provider=self._provider.name,
            model=model_label,
            stream=_iter_chunks(),
        )
