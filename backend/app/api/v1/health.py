"""Endpoint di verifica reale dello stato di backend e provider Ollama."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Request

from app import __version__
from app.providers.base import ModelProvider
from app.schemas.health import HealthResponse, OllamaHealthResponse

router = APIRouter(tags=["health"])


def _get_provider(request: Request) -> ModelProvider:
    return request.app.state.provider


@router.get("/health", response_model=HealthResponse)
async def get_health(request: Request) -> HealthResponse:
    """Verifica lo stato reale del backend e del modello AI locale configurato."""
    provider = _get_provider(request)
    provider_health = await provider.check_health()

    return HealthResponse(
        connected=True,
        status=provider_health.status,
        message=provider_health.message,
        backend_version=__version__,
        provider=provider_health.provider,
        model=provider_health.configured_model,
        ollama_available=provider_health.available,
        model_available=provider_health.model_available,
        installed_models=provider_health.installed_models,
        instance_id=getattr(getattr(request.app.state, "auth_manager", None), "instance_id", None),
        checked_at=datetime.now(timezone.utc),
    )


@router.get("/providers/ollama/health", response_model=OllamaHealthResponse)
async def get_ollama_health(request: Request) -> OllamaHealthResponse:
    """Verifica esplicitamente disponibilità di Ollama e modelli installati."""
    provider = _get_provider(request)
    provider_health = await provider.check_health()

    return OllamaHealthResponse(
        provider="ollama",
        status=provider_health.status,
        available=provider_health.available,
        model_available=provider_health.model_available,
        configured_model=provider_health.configured_model,
        installed_models=provider_health.installed_models,
        message=provider_health.message,
        checked_at=datetime.now(timezone.utc),
    )
