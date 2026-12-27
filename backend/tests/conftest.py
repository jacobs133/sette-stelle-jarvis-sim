"""Fixture condivise per testare le API senza dipendere da Ollama reale."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from fastapi.testclient import TestClient

from app.config import Settings
from app.errors import ProviderUnavailableError
from app.main import create_app
from app.providers.base import (
    GenerationRequest,
    GenerationResult,
    ModelProvider,
    ProviderHealth,
)


class StubModelProvider(ModelProvider):
    """Provider di test esplicito (usato SOLO in pytest per isolare il Core)."""

    def __init__(
        self,
        *,
        health: ProviderHealth | None = None,
        reply: str = "Risposta di test dal provider isolato.",
        error: Exception | None = None,
        stream_chunks: list[str] | None = None,
        stream_error: Exception | None = None,
        stream_delay: float = 0.0,
    ) -> None:
        self._health = health or ProviderHealth(
            provider="stub",
            status="model_ready",
            available=True,
            model_available=True,
            configured_model="llama3.1:8b",
            installed_models=["llama3.1:8b"],
            message="Provider di test pronto.",
        )
        self._reply = reply
        self._error = error
        self._stream_chunks = stream_chunks
        self._stream_error = stream_error
        self._stream_delay = stream_delay
        self.stream_closed = False
        self.stream_calls = 0
        self.last_request: GenerationRequest | None = None

    @property
    def name(self) -> str:
        return self._health.provider

    @property
    def default_model(self) -> str:
        return self._health.configured_model

    async def check_health(self) -> ProviderHealth:
        return self._health

    async def list_models(self) -> list[str]:
        if not self._health.available:
            raise ProviderUnavailableError()
        return list(self._health.installed_models)

    async def generate(self, request: GenerationRequest) -> GenerationResult:
        self.last_request = request
        if self._error is not None:
            raise self._error
        return GenerationResult(
            text=self._reply,
            provider=self.name,
            model=request.model or self._health.configured_model,
            duration_ms=12,
        )

    def stream(self, request: GenerationRequest) -> AsyncIterator[str]:
        self.last_request = request
        self.stream_calls += 1
        self.stream_closed = False
        chunks = [self._reply] if self._stream_chunks is None else list(self._stream_chunks)
        err = self._stream_error if self._stream_error is not None else self._error

        async def _iter() -> AsyncIterator[str]:
            try:
                if err is not None:
                    raise err
                for chunk in chunks:
                    if self._stream_delay > 0:
                        await asyncio.sleep(self._stream_delay)
                    yield chunk
            finally:
                self.stream_closed = True

        return _iter()


def build_test_client(
    *,
    provider: ModelProvider | None = None,
    settings: Settings | None = None,
) -> tuple[TestClient, StubModelProvider | ModelProvider]:
    active_settings = settings or Settings(
        host="127.0.0.1",
        port=8000,
        ollama_url="http://127.0.0.1:11434",
        ollama_model="llama3.1:8b",
        runtime_mode="test",
        auth_mode="disabled_for_tests",
    )
    active_provider = provider or StubModelProvider()
    app = create_app(settings=active_settings, provider=active_provider)
    return TestClient(app), active_provider
