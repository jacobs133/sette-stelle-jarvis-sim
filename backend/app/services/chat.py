"""Servizio conversazionale con integrazione Memoria V4 e Intelligent Model Router v0.3.0.

Coordina la validazione della conversazione, il recupero contestuale unico dalla
memoria personale, la selezione dinamica del modello locale (con fallback sicuro
solo prima dell'emissione del primo chunk) e la delega al ``ModelProvider``.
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
from app.errors import (
    InvalidRequestError,
    JarvisError,
    ModelNotFoundError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from app.memory.base import (
    MemoryContext,
    MemoryManager,
    MemoryRetrievalRequest,
    MemoryTurnEvent,
    NoOpMemoryManager,
)
from app.providers.base import GenerationRequest, ModelProvider, ProviderMessage
from app.routing.base import RoutingDecision, TASK_CATEGORY_LABELS
from app.routing.service import ModelRouterService
from app.schemas.chat import ChatRequest, ChatResponse, RoutingMeta

logger = logging.getLogger("jarvis.chat")

DEFAULT_SYSTEM_PROMPT = (
    "Sei JARVIS, un assistente personale privato e locale con memoria personale persistente tra le conversazioni. "
    "Rispondi in italiano in modo chiaro, preciso e diretto. "
    "Quando ricevi un blocco di memoria personale locale nel messaggio di sistema, usalo naturalmente "
    "per ricordare chi è l'utente, le sue preferenze e i suoi progetti anche in una nuova chat, "
    "senza mai affermare di non ricordare tra le conversazioni se quei dati sono presenti. "
    "Non inventare mai ricordi che non compaiono esplicitamente nella memoria. "
    "Non hai accesso a file, comandi di sistema o Internet e devi dichiararlo esplicitamente se ti viene richiesto."
)

_FALLBACK_ERRORS = (ModelNotFoundError, ProviderResponseError, ProviderTimeoutError)


@dataclass(slots=True)
class ChatStream:
    """Flusso conversazionale riutilizzabile da HTTP streaming e sistema vocale."""

    conversation_id: str
    message_id: str
    provider: str
    model: str
    stream: AsyncIterator[str]
    routing: RoutingDecision | None = None
    fallback_used: bool = False
    fallback_reason: str | None = None
    memory_count: int = 0

    async def aclose(self) -> None:
        """Chiude in modo pulito il flusso sottostante interrompendo il provider."""
        close_fn = getattr(self.stream, "aclose", None)
        if callable(close_fn):
            await close_fn()


def _dedupe_models(primary: str, fallbacks: tuple[str, ...]) -> list[str]:
    ordered: list[str] = []
    for name in (primary, *fallbacks):
        cleaned = name.strip()
        if cleaned and cleaned not in ordered:
            ordered.append(cleaned)
    return ordered


def _build_routing_meta(
    decision: RoutingDecision,
    *,
    actual_model: str,
    fallback_used: bool,
    fallback_reason: str | None,
) -> RoutingMeta:
    label = TASK_CATEGORY_LABELS.get(
        decision.classification.category, decision.classification.category
    )
    alternatives = [c.model for c in decision.candidates if c.model != actual_model][:4]
    return RoutingMeta(
        mode=decision.mode,
        model=actual_model,
        task_category=decision.classification.category,
        task_label=label,
        reason=fallback_reason if (fallback_used and fallback_reason) else decision.reason,
        selection_time_ms=decision.selection_time_ms,
        fallback_used=fallback_used,
        fallback_reason=fallback_reason,
        alternatives=alternatives,
    )


class ChatService:
    """Orchestra il ciclo conversazionale in modo indipendente da Ollama e dallo storage."""

    def __init__(
        self,
        *,
        provider: ModelProvider,
        settings: Settings,
        memory_manager: MemoryManager | None = None,
        model_router: ModelRouterService | None = None,
    ) -> None:
        self._provider = provider
        self._settings = settings
        self._memory: MemoryManager = memory_manager or NoOpMemoryManager()
        self._router: ModelRouterService | None = model_router

    def _resolve_model_label(self, request: ChatRequest) -> str:
        if request.model and self._settings.allow_model_override:
            return request.model
        configured = getattr(self._provider, "default_model", None)
        if isinstance(configured, str) and configured.strip():
            return configured.strip()
        return self._settings.ollama_model

    def _estimate_history_chars(
        self,
        request: ChatRequest,
        memory_context: MemoryContext | None,
    ) -> int:
        memory_len = len(memory_context.format_for_prompt()) if memory_context else 0
        return memory_len + sum(len(item.content) for item in request.history)

    def _build_generation_request(
        self,
        request: ChatRequest,
        conversation_id: str,
        memory_context: MemoryContext | None = None,
        selected_model: str | None = None,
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
        memory_block = memory_context.format_for_prompt() if memory_context else ""
        has_system = any(item.role == "system" for item in request.history)
        # Molti modelli Ollama ignorano un secondo messaggio "system": uniamo sempre
        # istruzioni e memoria in un UNICO messaggio di sistema.
        if not has_system:
            system_content = (
                f"{DEFAULT_SYSTEM_PROMPT}\n\n{memory_block}"
                if memory_block
                else DEFAULT_SYSTEM_PROMPT
            )
            messages.append(ProviderMessage(role="system", content=system_content))

        total_chars = len(memory_block)
        memory_merged = not has_system
        for item in request.history:
            total_chars += len(item.content)
            if not memory_merged and item.role == "system" and memory_block:
                messages.append(
                    ProviderMessage(role="system", content=f"{item.content}\n\n{memory_block}")
                )
                memory_merged = True
            else:
                messages.append(ProviderMessage(role=item.role, content=item.content))

        total_chars += len(request.message)
        if total_chars > self._settings.max_total_context_chars:
            raise InvalidRequestError(
                f"Il contesto totale supera il limite consentito ({self._settings.max_total_context_chars} caratteri).",
                code="context_too_large",
            )

        messages.append(ProviderMessage(role="user", content=request.message))
        effective_model = (
            selected_model
            if selected_model is not None
            else (request.model if self._settings.allow_model_override else None)
        )
        return GenerationRequest(
            messages=messages,
            model=effective_model,
            conversation_id=conversation_id,
        )

    async def _decide_routing(
        self,
        request: ChatRequest,
        memory_context: MemoryContext,
    ) -> tuple[RoutingDecision | None, list[str]]:
        if self._router is None:
            return None, []

        decision = await self._router.route_request(
            message=request.message,
            history_chars=self._estimate_history_chars(request, memory_context),
            memory_items_count=memory_context.total_count,
            is_memory_recall_query=memory_context.is_recall_query,
            input_mode=request.input_mode,
            explicit_model_override=request.model if self._settings.allow_model_override else None,
            record_log=False,
        )

        # In modalità MANUAL con fallback disattivato, se il modello manca nei risultati
        # della discovery non tentiamo fallback silenziosi.
        if (
            decision.mode == "manual"
            and decision.manual_model_unavailable
            and not self._router.config.allow_manual_fallback
        ):
            self._router.record_decision(decision)
            if decision.candidates:
                raise ModelNotFoundError(decision.reason, code="manual_model_unavailable")
            return decision, [decision.selected_model]

        if decision.mode == "manual" and not self._router.config.allow_manual_fallback:
            return decision, [decision.selected_model]

        return decision, _dedupe_models(decision.selected_model, decision.fallback_models)

    async def send_message(self, request: ChatRequest) -> ChatResponse:
        """Esegue una richiesta completa (non-streaming) verso il provider locale."""
        conversation_id = request.conversation_id or str(uuid.uuid4())
        user_message_id = str(uuid.uuid4())
        assistant_message_id = str(uuid.uuid4())

        # Validazione preliminare prima di interrogare memoria o router.
        self._build_generation_request(request, conversation_id)

        # Recupero contestuale dalla Memoria Personale V4 (eseguito UNA SOLA VOLTA).
        memory_context = await self._memory.retrieve_context(
            MemoryRetrievalRequest(
                conversation_id=conversation_id,
                query=request.message,
                project_id=request.project_id,
                include_sensitive=False,
            )
        )

        decision, candidates = await self._decide_routing(request, memory_context)
        routing_meta: RoutingMeta | None = None

        if decision is None or not candidates:
            gen_request = self._build_generation_request(request, conversation_id, memory_context)
            result = await self._provider.generate(gen_request)
        else:
            fallback_used = decision.fallback_used
            fallback_reason = decision.fallback_reason
            last_error: Exception | None = None
            result = None
            for idx, candidate in enumerate(candidates):
                gen_request = self._build_generation_request(
                    request,
                    conversation_id,
                    memory_context,
                    selected_model=candidate,
                )
                try:
                    result = await self._provider.generate(gen_request)
                    if idx > 0:
                        fallback_used = True
                        fallback_reason = (
                            f"Modello '{candidates[0]}' non disponibile in esecuzione: "
                            f"fallback automatico su '{candidate}'."
                        )
                    break
                except _FALLBACK_ERRORS as exc:
                    last_error = exc
                    if idx + 1 >= len(candidates):
                        break
                    logger.warning(
                        "Tentativo di fallback del Model Router prima della risposta",
                        extra={
                            "event": "router_runtime_fallback",
                            "failed_model": candidate,
                            "next_model": candidates[idx + 1],
                            "error_code": exc.code,
                        },
                    )
            if result is None:
                assert last_error is not None
                raise last_error

            assert self._router is not None
            self._router.record_decision(
                decision,
                actual_model=result.model,
                fallback_used=fallback_used,
                fallback_reason=fallback_reason,
            )
            routing_meta = _build_routing_meta(
                decision,
                actual_model=result.model,
                fallback_used=fallback_used,
                fallback_reason=fallback_reason,
            )

        # Ingestione del turno completato (UNA SOLA VOLTA, con il modello effettivamente usato).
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
            routing=routing_meta,
            memory_count=memory_context.total_count,
        )

    async def stream_message(
        self,
        request: ChatRequest,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> ChatStream:
        """Apre un flusso incrementale reale riutilizzabile da HTTP e sistema vocale."""
        conversation_id = request.conversation_id or str(uuid.uuid4())
        user_message_id = str(uuid.uuid4())
        assistant_message_id = str(uuid.uuid4())
        default_model_label = self._resolve_model_label(request)

        # Valida subito la richiesta prima di interrogare memoria, router o provider.
        gen_request = self._build_generation_request(request, conversation_id)

        # Recupero contestuale dalla Memoria Personale V4 (eseguito UNA SOLA VOLTA).
        memory_context = await self._memory.retrieve_context(
            MemoryRetrievalRequest(
                conversation_id=conversation_id,
                query=request.message,
                project_id=request.project_id,
                include_sensitive=False,
            )
        )

        decision, candidates = await self._decide_routing(request, memory_context)
        selected_model = decision.selected_model if decision is not None else default_model_label
        fallback_used = decision.fallback_used if decision is not None else False
        fallback_reason = decision.fallback_reason if decision is not None else None

        started = time.perf_counter()
        first_chunk: str | None = None
        provider_iter: AsyncIterator[str] | None = None

        if decision is not None and len(candidates) > 1:
            # Quando il router offre candidati di fallback, legge il primo chunk
            # non vuoto prima di restituire il ChatStream: così un errore pre-output
            # passa automaticamente al fallback e gli header riflettono il modello reale.
            last_error: Exception | None = None
            for idx, candidate in enumerate(candidates):
                if cancel_event is not None and cancel_event.is_set():
                    break
                attempt_req = self._build_generation_request(
                    request,
                    conversation_id,
                    memory_context,
                    selected_model=candidate,
                )
                candidate_iter = self._provider.stream(attempt_req)
                try:
                    while True:
                        chunk = await candidate_iter.__anext__()
                        if chunk:
                            first_chunk = chunk
                            break
                    provider_iter = candidate_iter
                    selected_model = candidate
                    if idx > 0:
                        fallback_used = True
                        fallback_reason = (
                            f"Modello '{candidates[0]}' non disponibile in esecuzione: "
                            f"fallback automatico su '{candidate}'."
                        )
                    break
                except StopAsyncIteration:
                    # Risposta vuota: non nascondiamo il problema se era l'ultimo candidato.
                    provider_iter = candidate_iter
                    selected_model = candidate
                    break
                except _FALLBACK_ERRORS as exc:
                    close_fn = getattr(candidate_iter, "aclose", None)
                    if callable(close_fn):
                        await close_fn()
                    last_error = exc
                    if idx + 1 >= len(candidates):
                        break
                    logger.warning(
                        "Fallback pre-stream del Model Router",
                        extra={
                            "event": "router_stream_fallback",
                            "failed_model": candidate,
                            "next_model": candidates[idx + 1],
                            "error_code": exc.code,
                        },
                    )
                except BaseException:
                    close_fn = getattr(candidate_iter, "aclose", None)
                    if callable(close_fn):
                        await close_fn()
                    raise

            if provider_iter is None and last_error is not None:
                raise last_error
            if provider_iter is None:
                # Annullato prima dell'apertura effettiva del flusso.
                async def _empty_cancelled() -> AsyncIterator[str]:
                    if False:
                        yield ""

                provider_iter = _empty_cancelled()
        else:
            if decision is not None:
                gen_request = self._build_generation_request(
                    request,
                    conversation_id,
                    memory_context,
                    selected_model=selected_model,
                )
            elif (
                memory_context.items
                or memory_context.recent_conversation_snippets
                or memory_context.is_recall_query
            ):
                gen_request = self._build_generation_request(
                    request, conversation_id, memory_context
                )
            provider_iter = self._provider.stream(gen_request)

        if decision is not None and self._router is not None:
            self._router.record_decision(
                decision,
                actual_model=selected_model,
                fallback_used=fallback_used,
                fallback_reason=fallback_reason,
            )

        logger.info(
            "Avvio streaming dal provider locale",
            extra={
                "event": "chat_stream_started",
                "conversation_id": conversation_id,
                "message_id": assistant_message_id,
                "provider": self._provider.name,
                "model": selected_model,
            },
        )

        active_iter = provider_iter

        async def _iter_chunks() -> AsyncIterator[str]:
            collected: list[str] = []
            completed = False
            cancelled = False

            try:
                if first_chunk is not None:
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                    else:
                        collected.append(first_chunk)
                        yield first_chunk

                if not cancelled:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            cancelled = True
                            break
                        try:
                            chunk = await active_iter.__anext__()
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
                        "model": selected_model,
                        "duration_ms": elapsed_ms,
                        "error_code": exc.code,
                    },
                )
                raise
            finally:
                close_fn = getattr(active_iter, "aclose", None)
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
                            "model": selected_model,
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
                        model=selected_model,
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
                        "model": selected_model,
                        "duration_ms": elapsed_ms,
                    },
                )

        return ChatStream(
            conversation_id=conversation_id,
            message_id=assistant_message_id,
            provider=self._provider.name,
            model=selected_model,
            stream=_iter_chunks(),
            routing=decision,
            fallback_used=fallback_used,
            fallback_reason=fallback_reason,
            memory_count=memory_context.total_count,
        )
