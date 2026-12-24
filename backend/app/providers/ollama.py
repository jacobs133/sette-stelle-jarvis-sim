"""Implementazione concreta di ModelProvider per Ollama locale.

Comunica esclusivamente con l'URL configurato lato server tramite HTTP REST
(nessun URL fornito dal client, nessun redirect automatico, nessun comando OS).
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator

import httpx

from app.errors import (
    FeatureNotImplementedError,
    ModelNotFoundError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from app.providers.base import (
    GenerationRequest,
    GenerationResult,
    ModelProvider,
    ProviderHealth,
)


def _model_matches(configured: str, installed: list[str]) -> bool:
    """Confronta il nome modello tollerando il tag implicito ``:latest``."""
    target = configured.strip()
    if target in installed:
        return True
    if ":" not in target and f"{target}:latest" in installed:
        return True
    if target.endswith(":latest") and target[: -len(":latest")] in installed:
        return True
    return False


class OllamaProvider(ModelProvider):
    """Adapter REST locale per Ollama (``GET /api/tags`` e ``POST /api/chat``)."""

    def __init__(
        self,
        *,
        base_url: str,
        default_model: str,
        health_timeout_seconds: float = 2.5,
        chat_timeout_seconds: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._default_model = default_model.strip()
        self._health_timeout = health_timeout_seconds
        self._chat_timeout = chat_timeout_seconds
        self._transport = transport

    @property
    def name(self) -> str:
        return "ollama"

    @property
    def default_model(self) -> str:
        return self._default_model

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout,
            follow_redirects=False,
            transport=self._transport,
        )

    async def list_models(self) -> list[str]:
        try:
            async with self._client(self._health_timeout) as client:
                response = await client.get("/api/tags")
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                "Ollama non ha risposto entro il tempo limite durante la verifica dei modelli."
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(
                "Ollama non è raggiungibile. Assicurati che il servizio sia avviato in locale."
            ) from exc

        if response.status_code != 200:
            raise ProviderResponseError(
                f"Ollama ha restituito uno stato inatteso ({response.status_code})."
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderResponseError("Risposta JSON non valida da Ollama (/api/tags).") from exc

        raw_models = payload.get("models")
        if not isinstance(raw_models, list):
            raise ProviderResponseError("Formato elenco modelli non valido da Ollama.")

        names: list[str] = []
        for item in raw_models:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                name = item["name"].strip()
                if name:
                    names.append(name)
        return names

    async def check_health(self) -> ProviderHealth:
        try:
            installed = await self.list_models()
        except (ProviderUnavailableError, ProviderTimeoutError):
            return ProviderHealth(
                provider=self.name,
                status="ollama_unreachable",
                available=False,
                model_available=False,
                configured_model=self._default_model,
                installed_models=[],
                message=(
                    "Backend operativo, ma Ollama non è raggiungibile. "
                    "Avvia Ollama sul computer e riprova."
                ),
            )
        except ProviderResponseError as exc:
            return ProviderHealth(
                provider=self.name,
                status="ollama_unreachable",
                available=False,
                model_available=False,
                configured_model=self._default_model,
                installed_models=[],
                message=f"Backend operativo, ma Ollama ha risposto in modo anomalo: {exc.message}",
            )

        if not _model_matches(self._default_model, installed):
            hint = (
                f"Modelli disponibili: {', '.join(installed)}."
                if installed
                else "Nessun modello installato al momento."
            )
            return ProviderHealth(
                provider=self.name,
                status="model_missing",
                available=True,
                model_available=False,
                configured_model=self._default_model,
                installed_models=installed,
                message=(
                    f"Ollama è attivo, ma il modello configurato '{self._default_model}' "
                    f"non è installato. {hint}"
                ),
            )

        return ProviderHealth(
            provider=self.name,
            status="model_ready",
            available=True,
            model_available=True,
            configured_model=self._default_model,
            installed_models=installed,
            message=f"Ollama operativo e modello '{self._default_model}' pronto.",
        )

    async def generate(self, request: GenerationRequest) -> GenerationResult:
        model_name = (request.model or self._default_model).strip()
        started = time.perf_counter()

        payload = {
            "model": model_name,
            "stream": False,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
        }

        try:
            async with self._client(self._chat_timeout) as client:
                response = await client.post("/api/chat", json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                "Ollama ha superato il tempo limite durante la generazione della risposta."
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(
                "Ollama non è raggiungibile. Avvia Ollama sul computer e riprova."
            ) from exc

        if response.status_code == 404:
            raise ModelNotFoundError(
                f"Il modello '{model_name}' non è installato in Ollama."
            )
        if response.status_code != 200:
            raise ProviderResponseError(
                f"Errore di Ollama durante la generazione (HTTP {response.status_code})."
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderResponseError("Risposta JSON non valida da Ollama (/api/chat).") from exc

        message_obj = data.get("message")
        content = message_obj.get("content") if isinstance(message_obj, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ProviderResponseError("Ollama ha restituito una risposta vuota o inattesa.")

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        resolved_model = data.get("model") if isinstance(data.get("model"), str) else model_name
        return GenerationResult(
            text=content,
            provider=self.name,
            model=resolved_model,
            duration_ms=elapsed_ms,
        )

    def stream(self, request: GenerationRequest) -> AsyncIterator[str]:
        async def _not_ready() -> AsyncIterator[str]:
            raise FeatureNotImplementedError(
                "Lo streaming token-per-token da Ollama sarà attivato nella Fase 2 (SSE).",
                code="streaming_not_implemented",
            )
            yield ""  # pragma: no cover

        return _not_ready()
