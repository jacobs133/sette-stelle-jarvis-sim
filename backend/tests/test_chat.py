"""Test per il ciclo conversazionale di Fase 1 (POST /chat e POST /chat/stream)."""

from __future__ import annotations

import asyncio
import logging

from app.config import Settings
from app.errors import ModelNotFoundError, ProviderResponseError, ProviderUnavailableError
from app.memory.base import (
    MemoryContext,
    MemoryManager,
    MemoryRetrievalRequest,
    MemoryTurnEvent,
)
from app.schemas.chat import ChatRequest
from app.services.chat import ChatService
from tests.conftest import StubModelProvider, build_test_client


class _SpyMemory(MemoryManager):
    def __init__(self) -> None:
        self.recorded_turns: list[MemoryTurnEvent] = []

    @property
    def persistent(self) -> bool:
        return True

    async def retrieve_context(self, request: MemoryRetrievalRequest) -> MemoryContext:
        return MemoryContext(items=())

    async def record_turn(self, event: MemoryTurnEvent) -> None:
        self.recorded_turns.append(event)


def test_chat_generates_conversation_id_and_preserves_structure() -> None:
    client, provider = build_test_client()
    response = client.post("/api/v1/chat", json={"message": "Ciao JARVIS"})
    assert response.status_code == 200
    body = response.json()
    assert body["conversation_id"]
    assert body["message_id"]
    assert body["role"] == "assistant"
    assert body["reply"] == "Risposta di test dal provider isolato."
    assert body["streamed"] is False
    assert isinstance(provider, StubModelProvider)
    assert provider.last_request is not None
    assert provider.last_request.messages[0].role == "system"
    assert provider.last_request.messages[-1].role == "user"
    assert provider.last_request.messages[-1].content == "Ciao JARVIS"


def test_chat_accepts_explicit_conversation_id_and_history_roles() -> None:
    client, provider = build_test_client()
    response = client.post(
        "/api/v1/chat",
        json={
            "conversation_id": "conv-123_abc",
            "message": "Cosa ti ho appena chiesto?",
            "history": [
                {"role": "system", "content": "Istruzioni personalizzate"},
                {"role": "user", "content": "Come ti chiami?"},
                {"role": "assistant", "content": "Sono JARVIS."},
            ],
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["conversation_id"] == "conv-123_abc"
    assert isinstance(provider, StubModelProvider)
    assert provider.last_request is not None
    roles = [m.role for m in provider.last_request.messages]
    assert roles == ["system", "user", "assistant", "user"]


def test_chat_stream_compat_returns_plain_text_and_headers() -> None:
    client, provider = build_test_client()
    response = client.post(
        "/api/v1/chat/stream",
        json={"conversation_id": "conv-ui-1", "message": "Ciao"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["x-jarvis-conversation-id"] == "conv-ui-1"
    assert response.headers["x-jarvis-streamed"] == "true"
    assert response.headers["x-accel-buffering"] == "no"
    assert response.headers["cache-control"] == "no-store"
    assert response.text == "Risposta di test dal provider isolato."
    assert isinstance(provider, StubModelProvider)
    assert provider.stream_closed is True


def test_chat_stream_delivers_multiple_chunks_in_order() -> None:
    provider = StubModelProvider(stream_chunks=["Ciao ", "dallo ", "streaming!"])
    client, _ = build_test_client(provider=provider)
    with client.stream(
        "POST",
        "/api/v1/chat/stream",
        json={"conversation_id": "conv-multi-1", "message": "Parla"},
    ) as response:
        assert response.status_code == 200
        assert response.headers["x-jarvis-streamed"] == "true"
        assert response.headers["x-jarvis-conversation-id"] == "conv-multi-1"
        body = "".join(response.iter_text())

    assert body == "Ciao dallo streaming!"
    assert provider.stream_closed is True


def test_chat_stream_maps_pre_stream_errors_to_json() -> None:
    unavailable_client, _ = build_test_client(
        provider=StubModelProvider(stream_error=ProviderUnavailableError("Ollama spento."))
    )
    r1 = unavailable_client.post("/api/v1/chat/stream", json={"message": "Ciao"})
    assert r1.status_code == 503
    assert r1.json()["code"] == "ollama_unreachable"

    missing_client, _ = build_test_client(
        provider=StubModelProvider(stream_error=ModelNotFoundError("Modello assente."))
    )
    r2 = missing_client.post("/api/v1/chat/stream", json={"message": "Ciao"})
    assert r2.status_code == 404
    assert r2.json()["code"] == "model_missing"

    empty_client, _ = build_test_client(
        provider=StubModelProvider(stream_chunks=[])
    )
    r3 = empty_client.post("/api/v1/chat/stream", json={"message": "Ciao"})
    assert r3.status_code == 502
    assert r3.json()["code"] == "empty_stream_response"


def test_chat_rejects_blank_message_and_arbitrary_fields() -> None:
    client, _ = build_test_client()
    assert client.post("/api/v1/chat", json={"message": "   "}).status_code == 422
    assert (
        client.post(
            "/api/v1/chat",
            json={"message": "Ciao", "ollama_url": "http://169.254.169.254"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/chat",
            json={"message": "Ciao", "conversation_id": "../bad/id"},
        ).status_code
        == 422
    )


def test_chat_blocks_model_override_when_disabled() -> None:
    client, _ = build_test_client(settings=Settings(allow_model_override=False))
    response = client.post("/api/v1/chat", json={"message": "Ciao", "model": "other:7b"})
    assert response.status_code == 400
    assert response.json()["code"] == "model_override_disabled"


def test_chat_maps_provider_errors_cleanly() -> None:
    unavailable_client, _ = build_test_client(
        provider=StubModelProvider(error=ProviderUnavailableError("Ollama spento."))
    )
    r1 = unavailable_client.post("/api/v1/chat", json={"message": "Ciao"})
    assert r1.status_code == 503
    assert r1.json()["code"] == "ollama_unreachable"

    missing_client, _ = build_test_client(
        provider=StubModelProvider(error=ModelNotFoundError("Modello assente."))
    )
    r2 = missing_client.post("/api/v1/chat", json={"message": "Ciao"})
    assert r2.status_code == 404
    assert r2.json()["code"] == "model_missing"


def test_logs_never_include_prompt_or_reply(caplog) -> None:
    secret_prompt = "TESTO_PRIVATO_DA_NON_LOGGARE_123"
    secret_reply = "RISPOSTA_PRIVATA_DA_NON_LOGGARE_456"
    client, _ = build_test_client(
        provider=StubModelProvider(reply=secret_reply, stream_chunks=[secret_reply])
    )
    with caplog.at_level(logging.INFO, logger="jarvis"):
        r_sync = client.post("/api/v1/chat", json={"message": secret_prompt})
        r_stream = client.post("/api/v1/chat/stream", json={"message": secret_prompt})
    assert r_sync.status_code == 200
    assert r_stream.status_code == 200
    combined = " ".join(record.getMessage() for record in caplog.records)
    assert secret_prompt not in combined
    assert secret_reply not in combined


async def test_chat_service_stream_cancel_event_stops_and_skips_memory_record() -> None:
    provider = StubModelProvider(stream_chunks=["Uno", "Due", "Tre"])
    memory = _SpyMemory()
    service = ChatService(provider=provider, settings=Settings(), memory_manager=memory)
    cancel_event = asyncio.Event()

    chat_stream = await service.stream_message(
        ChatRequest(conversation_id="conv-cancel", message="Conta"),
        cancel_event=cancel_event,
    )
    received: list[str] = []
    async for chunk in chat_stream.stream:
        received.append(chunk)
        cancel_event.set()

    assert received == ["Uno"]
    assert provider.stream_closed is True
    assert memory.recorded_turns == []


async def test_chat_service_stream_early_aclose_closes_provider() -> None:
    provider = StubModelProvider(stream_chunks=["Alfa", "Beta", "Gamma"])
    memory = _SpyMemory()
    service = ChatService(provider=provider, settings=Settings(), memory_manager=memory)

    chat_stream = await service.stream_message(
        ChatRequest(conversation_id="conv-close", message="Inizia")
    )
    first = await chat_stream.stream.__anext__()
    await chat_stream.aclose()

    assert first == "Alfa"
    assert provider.stream_closed is True
    assert memory.recorded_turns == []


async def test_chat_service_stream_records_turn_only_on_full_completion() -> None:
    provider = StubModelProvider(stream_chunks=["Ciao ", "JARVIS"])
    memory = _SpyMemory()
    service = ChatService(provider=provider, settings=Settings(), memory_manager=memory)

    chat_stream = await service.stream_message(
        ChatRequest(conversation_id="conv-ok", message="Saluta")
    )
    text = "".join([chunk async for chunk in chat_stream.stream])

    assert text == "Ciao JARVIS"
    assert provider.stream_closed is True
    assert len(memory.recorded_turns) == 1
    assert memory.recorded_turns[0].assistant_content == "Ciao JARVIS"


async def test_chat_service_stream_logs_metadata_only_on_error(caplog) -> None:
    secret_prompt = "PROMPT_SEGRETO_STREAM_999"
    provider = StubModelProvider(
        stream_error=ProviderResponseError("Errore interno", code="provider_stream_error")
    )
    service = ChatService(provider=provider, settings=Settings())

    chat_stream = await service.stream_message(ChatRequest(message=secret_prompt))
    with caplog.at_level(logging.INFO, logger="jarvis"):
        try:
            async for _ in chat_stream.stream:
                pass
        except ProviderResponseError as exc:
            assert exc.code == "provider_stream_error"

    assert provider.stream_closed is True
    combined = " ".join(record.getMessage() for record in caplog.records)
    assert secret_prompt not in combined
