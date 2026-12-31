"""Schemi conversazionali predisposti per multi-turno e persistenza futura."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MessageRole = Literal["system", "user", "assistant"]

_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,120}$")


class ChatMessage(BaseModel):
    """Singolo messaggio strutturato con ruolo esplicito (nessun limite arbitrario)."""

    model_config = ConfigDict(extra="forbid")

    role: MessageRole
    content: str = Field(min_length=1)

    @field_validator("content")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Il contenuto del messaggio non può essere vuoto.")
        return cleaned


class ChatRequest(BaseModel):
    """Richiesta conversazionale per POST /api/v1/chat e /api/v1/chat/stream."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: str | None = None
    project_id: str | None = None
    message: str = Field(min_length=1)
    history: list[ChatMessage] = Field(default_factory=list)
    model: str | None = None
    input_mode: Literal["text", "voice"] = "text"
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    num_ctx: int | None = Field(default=None, ge=256, le=262_144)
    images: list[str] = Field(default_factory=list, max_length=4)

    @field_validator("images")
    @classmethod
    def validate_images(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in value[:4]:
            item = (raw or "").strip()
            if not item:
                continue
            # Rimuove eventuale prefisso data URI PNG/JPEG/WEBP consentito.
            if item.startswith("data:"):
                low = item[:32].lower()
                if not any(low.startswith(p) for p in ("data:image/png;base64,", "data:image/jpeg;base64,", "data:image/webp;base64,")):
                    raise ValueError("Formato immagine data URI non supportato (usa PNG, JPEG o WEBP base64).")
                item = item.split(",", 1)[1].strip()
            if len(item) > 8_000_000:
                raise ValueError("Immagine allegata troppo grande (limite ~6 MB).")
            cleaned.append(item)
        return cleaned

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
    context_mode: Literal["full", "windowed", "chunked"] = "full"
    chunks_total: int = Field(default=1, ge=1)
    chunks_sent: int = Field(default=1, ge=1)
    message_saved: bool = True
