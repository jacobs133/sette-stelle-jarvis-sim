"""Servizio conversazionale di Fase 1 (senza persistenza SQLite).

Coordina la validazione della conversazione, la composizione dei messaggi con
ruoli (``system``, ``user``, ``assistant``) e la delega al ``ModelProvider``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timezone

from app.config import Settings
from app.errors import InvalidRequestError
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

    def stream_message(self, request: ChatRequest) -> AsyncIterator[str]:
        """Punto di estensione predisposto per lo streaming token-per-token (Fase 2)."""
        conversation_id = request.conversation_id or str(uuid.uuid4())
        gen_request = self._build_generation_request(request, conversation_id)
        return self._provider.stream(gen_request)
