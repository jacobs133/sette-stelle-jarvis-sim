"""Test unitari per OllamaProvider usando httpx.MockTransport (nessuna rete reale)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import httpx
import pytest

from app.errors import (
    ModelNotFoundError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from app.providers.base import GenerationRequest, ProviderMessage
from app.providers.ollama import OllamaProvider


class _NdjsonByteStream(httpx.AsyncByteStream):
    """Stream NDJSON controllabile per testare streaming incrementale e chiusura."""

    def __init__(
        self,
        lines: list[dict[str, object] | str],
        *,
        delay_seconds: float = 0.0,
        block_after: int | None = None,
    ) -> None:
        self._lines = lines
        self._delay_seconds = delay_seconds
        self._block_after = block_after
        self.closed = False
        self.started_blocking = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for idx, item in enumerate(self._lines):
            if self._block_after is not None and idx == self._block_after:
                self.started_blocking.set()
                await asyncio.Event().wait()
            if self._delay_seconds > 0:
                await asyncio.sleep(self._delay_seconds)
            raw = item if isinstance(item, str) else json.dumps(item)
            yield (raw + "\n").encode("utf-8")

    async def aclose(self) -> None:
        self.closed = True


def _sample_request() -> GenerationRequest:
    return GenerationRequest(messages=[ProviderMessage(role="user", content="Ehi")])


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
    result = await ok_provider.generate(_sample_request())
    assert result.text == "Ciao!"
    assert result.provider == "ollama"

    missing_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="assente:1b",
        transport=httpx.MockTransport(lambda req: httpx.Response(404, json={"error": "not found"})),
    )
    with pytest.raises(ModelNotFoundError):
        await missing_provider.generate(_sample_request())

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    timeout_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="llama3.1:8b",
        transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(ProviderTimeoutError):
        await timeout_provider.generate(_sample_request())

    def down_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    down_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="llama3.1:8b",
        transport=httpx.MockTransport(down_handler),
    )
    with pytest.raises(ProviderUnavailableError):
        await down_provider.generate(_sample_request())


async def test_ollama_generate_strips_thinking_tags() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "qwen3.5:27b",
                "message": {
                    "role": "assistant",
                    "thinking": "ragionamento interno nascosto",
                    "content": "<think>analisi segreta</think>\nRisposta finale.",
                },
            },
        )

    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(handler),
    )
    result = await provider.generate(_sample_request())
    assert result.text == "Risposta finale."


async def test_ollama_stream_yields_multiple_chunks_and_sets_stream_true() -> None:
    captured_payload: dict[str, object] = {}
    byte_stream = _NdjsonByteStream(
        [
            {"message": {"role": "assistant", "content": "Ciao "}, "done": False},
            {"message": {"role": "assistant", "content": "mondo"}, "done": False},
            {"message": {"role": "assistant", "content": "!"}, "done": True},
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        captured_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, stream=byte_stream)

    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(handler),
    )
    chunks = [chunk async for chunk in provider.stream(_sample_request())]

    assert captured_payload["stream"] is True
    assert captured_payload["model"] == "qwen3.5:27b"
    assert chunks == ["Ciao ", "mondo", "!"]
    assert byte_stream.closed is True


async def test_ollama_stream_filters_thinking_field_and_split_tags() -> None:
    byte_stream = _NdjsonByteStream(
        [
            {"message": {"thinking": "pensiero strutturato segreto"}, "done": False},
            {"message": {"content": "\n  "}, "done": False},
            {"message": {"content": "Ciao <thi"}, "done": False},
            {"message": {"content": "nk>ragionamento interno</th"}, "done": False},
            {"message": {"content": "ink> 3 < 5"}, "done": False},
            {"message": {"content": " ok"}, "done": True},
        ]
    )
    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=byte_stream)),
    )

    full_text = "".join([chunk async for chunk in provider.stream(_sample_request())])
    assert full_text == "Ciao  3 < 5 ok"
    assert "pensiero" not in full_text
    assert "ragionamento" not in full_text
    assert "<think>" not in full_text


async def test_ollama_stream_rejects_empty_and_thinking_only_responses() -> None:
    empty_stream = _NdjsonByteStream([{"message": {"content": ""}, "done": True}])
    empty_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=empty_stream)),
    )
    with pytest.raises(ProviderResponseError) as empty_exc:
        async for _ in empty_provider.stream(_sample_request()):
            pass
    assert empty_exc.value.code == "empty_stream_response"

    thinking_only_stream = _NdjsonByteStream(
        [
            {"message": {"thinking": "solo pensiero"}, "done": False},
            {"message": {"content": "<think>non chiuso"}, "done": True},
        ]
    )
    thinking_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, stream=thinking_only_stream)
        ),
    )
    with pytest.raises(ProviderResponseError) as think_exc:
        async for _ in thinking_provider.stream(_sample_request()):
            pass
    assert think_exc.value.code == "empty_stream_response"


async def test_ollama_stream_handles_http_errors_and_invalid_ndjson() -> None:
    missing_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="assente:1b",
        transport=httpx.MockTransport(lambda req: httpx.Response(404, json={"error": "not found"})),
    )
    with pytest.raises(ModelNotFoundError):
        async for _ in missing_provider.stream(_sample_request()):
            pass

    server_err_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(lambda req: httpx.Response(500, json={"error": "boom"})),
    )
    with pytest.raises(ProviderResponseError):
        async for _ in server_err_provider.stream(_sample_request()):
            pass

    bad_json_stream = _NdjsonByteStream(["{non valido"])
    bad_json_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=bad_json_stream)),
    )
    with pytest.raises(ProviderResponseError) as json_exc:
        async for _ in bad_json_provider.stream(_sample_request()):
            pass
    assert json_exc.value.code == "invalid_stream_chunk"


async def test_ollama_stream_handles_mid_stream_error_and_incomplete_stream() -> None:
    mid_err_stream = _NdjsonByteStream(
        [
            {"message": {"content": "Parte 1 "}, "done": False},
            {"error": "errore interno ollama"},
        ]
    )
    mid_err_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=mid_err_stream)),
    )
    received: list[str] = []
    with pytest.raises(ProviderResponseError) as err_exc:
        async for chunk in mid_err_provider.stream(_sample_request()):
            received.append(chunk)
    assert received == ["Parte 1 "]
    assert err_exc.value.code == "provider_stream_error"

    model_err_stream = _NdjsonByteStream([{"error": "model 'qwen3.5:27b' not found"}])
    model_err_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=model_err_stream)),
    )
    with pytest.raises(ModelNotFoundError):
        async for _ in model_err_provider.stream(_sample_request()):
            pass

    incomplete_stream = _NdjsonByteStream(
        [{"message": {"content": "Tronca"}, "done": False}]
    )
    incomplete_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=incomplete_stream)),
    )
    with pytest.raises(ProviderResponseError) as inc_exc:
        async for _ in incomplete_provider.stream(_sample_request()):
            pass
    assert inc_exc.value.code == "incomplete_stream"


async def test_ollama_stream_handles_timeout_and_connection_error() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    timeout_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(ProviderTimeoutError):
        async for _ in timeout_provider.stream(_sample_request()):
            pass

    def down_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    down_provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(down_handler),
    )
    with pytest.raises(ProviderUnavailableError):
        async for _ in down_provider.stream(_sample_request()):
            pass


async def test_ollama_stream_cancellation_closes_underlying_stream() -> None:
    byte_stream = _NdjsonByteStream(
        [
            {"message": {"content": "Primo"}, "done": False},
            {"message": {"content": "Secondo"}, "done": True},
        ],
        block_after=1,
    )
    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=byte_stream)),
    )
    received: list[str] = []

    async def _consume() -> None:
        async for chunk in provider.stream(_sample_request()):
            received.append(chunk)

    task = asyncio.create_task(_consume())
    await asyncio.wait_for(byte_stream.started_blocking.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert received == ["Primo"]
    assert byte_stream.closed is True


async def test_ollama_stream_early_aclose_closes_underlying_stream() -> None:
    byte_stream = _NdjsonByteStream(
        [
            {"message": {"content": "Uno"}, "done": False},
            {"message": {"content": "Due"}, "done": False},
            {"message": {"content": "Tre"}, "done": True},
        ]
    )
    provider = OllamaProvider(
        base_url="http://127.0.0.1:11434",
        default_model="qwen3.5:27b",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=byte_stream)),
    )
    iterator = provider.stream(_sample_request())
    first = await iterator.__anext__()
    await iterator.aclose()

    assert first == "Uno"
    assert byte_stream.closed is True
