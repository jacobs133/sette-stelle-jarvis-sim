"""Schemi conversazionali predisposti per multi-turno e persistenza futura."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MessageRole = Literal["system", "user", "assistant"]

_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,120}$")


class ChatMessage(BaseModel):
    """Singolo messaggio strutturato con ruolo esplicito."""

    model_config = ConfigDict(extra="forbid")

    role: MessageRole
    content: str = Field(min_length=1, max_length=10_000)

    @field_validator("content")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Il contenuto del messaggio non può essere vuoto.")
        return cleaned


class ChatRequest(BaseModel):
    """Richiesta conversazionale per POST /api/v1/chat e /api/v1/chat/stream.

    Compatibile sia con il payload minimo ``{"message": "..."}`` usato oggi
    dall'HTTP Adapter del frontend, sia con chiamate future che forniscono
    ``conversation_id``, ``history`` (ruoli ``system``/``user``/``assistant``)
    e ``model``.
    """

    model_config = ConfigDict(extra="forbid")

    conversation_id: str | None = None
    project_id: str | None = None
    message: str = Field(min_length=1, max_length=10_000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=100)
    model: str | None = None
    input_mode: Literal["text", "voice"] = "text"

    @field_validator("conversation_id", "project_id")
    @classmethod
    def validate_identifier(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not _CONVERSATION_ID_RE.fullmatch(cleaned):
            raise ValueError(
                "Identificativo non valido: usa solo lettere, numeri, '-' e '_' (max 100 caratteri)."
            )
        return cleaned

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Il messaggio non può essere vuoto.")
        return cleaned

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not _MODEL_NAME_RE.fullmatch(cleaned):
            raise ValueError("Nome modello non valido.")
        return cleaned


class RoutingMeta(BaseModel):
    """Metadati opzionali della decisione dell'Intelligent Model Router."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "speed", "quality", "manual"]
    model: str
    task_category: str
    task_label: str
    reason: str
    selection_time_ms: float = Field(ge=0.0)
    fallback_used: bool = False
    fallback_reason: str | None = None
    alternatives: list[str] = Field(default_factory=list)


class ChatResponse(BaseModel):
    """Risposta strutturata del ciclo conversazionale."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    message_id: str
    role: Literal["assistant"] = "assistant"
    reply: str
    provider: str
    model: str
    duration_ms: int = Field(ge=0)
    streamed: bool = False
    routing: RoutingMeta | None = None
    memory_count: int = Field(default=0, ge=0)
