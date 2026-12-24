"""Test per il ciclo conversazionale di Fase 1 (POST /chat e POST /chat/stream)."""

from __future__ import annotations

import logging

from app.config import Settings
from app.errors import ModelNotFoundError, ProviderUnavailableError
from tests.conftest import StubModelProvider, build_test_client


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
    client, _ = build_test_client()
    response = client.post(
        "/api/v1/chat/stream",
        json={"conversation_id": "conv-ui-1", "message": "Ciao"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["x-jarvis-conversation-id"] == "conv-ui-1"
    assert response.headers["x-jarvis-streamed"] == "false"
    assert response.text == "Risposta di test dal provider isolato."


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
    client, _ = build_test_client(provider=StubModelProvider(reply=secret_reply))
    with caplog.at_level(logging.INFO, logger="jarvis"):
        response = client.post("/api/v1/chat", json={"message": secret_prompt})
    assert response.status_code == 200
    combined = " ".join(record.getMessage() for record in caplog.records)
    assert secret_prompt not in combined
    assert secret_reply not in combined
