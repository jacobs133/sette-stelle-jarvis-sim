"""Test unitari per OllamaProvider usando httpx.MockTransport (nessuna rete reale)."""

from __future__ import annotations

import httpx
import pytest

from app.errors import (
    FeatureNotImplementedError,
    ModelNotFoundError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from app.providers.base import GenerationRequest, ProviderMessage
from app.providers.ollama import OllamaProvider


async def test_ollama_health_model_ready_with_latest_tag() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/tags"
        return httpx.Response(200, json={"models": [{"name": "llama3.1:latest"}]})

    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="llama3.1",
        transport=httpx.MockTransport(handler),
    )
    status = await provider.check_health()
    assert status.status == "model_ready"
    assert status.available is True
    assert status.model_available is True


async def test_ollama_health_model_missing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": "mistral:7b"}]})

    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen2.5:14b",
        transport=httpx.MockTransport(handler),
    )
    status = await provider.check_health()
    assert status.status == "model_missing"
    assert status.available is True
    assert status.model_available is False
    assert status.installed_models == ["mistral:7b"]


async def test_ollama_health_unreachable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="llama3.1:8b",
        transport=httpx.MockTransport(handler),
    )
    status = await provider.check_health()
    assert status.status == "ollama_unreachable"
    assert status.available is False


async def test_ollama_generate_success_and_errors() -> None:
    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        return httpx.Response(
            200,
            json={"model": "llama3.1:8b", "message": {"role": "assistant", "content": "Ciao!"}},
        )

    ok_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="llama3.1:8b",
        transport=httpx.MockTransport(ok_handler),
    )
    result = await ok_provider.generate(
        GenerationRequest(messages=[ProviderMessage(role="user", content="Ehi")])
    )
    assert result.text == "Ciao!"
    assert result.provider == "ollama"

    missing_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="assente:1b",
        transport=httpx.MockTransport(lambda req: httpx.Response(404, json={"error": "not found"})),
    )
    with pytest.raises(ModelNotFoundError):
        await missing_provider.generate(
            GenerationRequest(messages=[ProviderMessage(role="user", content="Ehi")])
        )

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    timeout_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="llama3.1:8b",
        transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(ProviderTimeoutError):
        await timeout_provider.generate(
            GenerationRequest(messages=[ProviderMessage(role="user", content="Ehi")])
        )

    def down_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    down_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="llama3.1:8b",
        transport=httpx.MockTransport(down_handler),
    )
    with pytest.raises(ProviderUnavailableError):
        await down_provider.generate(
            GenerationRequest(messages=[ProviderMessage(role="user", content="Ehi")])
        )


async def test_ollama_stream_raises_not_implemented_in_phase_1() -> None:
    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="llama3.1:8b",
    )
    with pytest.raises(FeatureNotImplementedError):
        async for _ in provider.stream(
            GenerationRequest(messages=[ProviderMessage(role="user", content="Ehi")])
        ):
            pass
