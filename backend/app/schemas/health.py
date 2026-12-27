"""Schemi di stato e verifica disponibilita di backend e provider locali."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Stati reali e distinti richiesti dall'architettura.
# "backend_unreachable" e gestito lato client quando la richiesta HTTP fallisce.
SystemReadinessState = Literal[
    "backend_ready",
    "ollama_unreachable",
    "model_missing",
    "model_ready",
]


class HealthResponse(BaseModel):
    """Risposta di GET /api/v1/health (retrocompatibile con HttpAdapter.health)."""

    model_config = ConfigDict(extra="forbid")

    connected: bool = True
    status: SystemReadinessState
    message: str
    backend_version: str
    provider: str
    model: str | None = None
    ollama_available: bool = False
    model_available: bool = False
    installed_models: list[str] = Field(default_factory=list)
    instance_id: str | None = None
    checked_at: datetime


class OllamaHealthResponse(BaseModel):
    """Risposta dettagliata di GET /api/v1/providers/ollama/health."""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["ollama"] = "ollama"
    status: Literal["ollama_unreachable", "model_missing", "model_ready"]
    available: bool
    model_available: bool
    configured_model: str
    installed_models: list[str] = Field(default_factory=list)
    message: str
    checked_at: datetime


class ErrorResponse(BaseModel):
    """Formato uniforme degli errori restituiti dal backend."""

    model_config = ConfigDict(extra="forbid")

    error: str
    code: str
    request_id: str | None = None
