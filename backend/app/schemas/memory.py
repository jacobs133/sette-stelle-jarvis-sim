"""Schemi Pydantic per le API REST della Memoria Personale Avanzata (V4)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.memory.base import (
    EpistemicStatus,
    MemoryKind,
    MemoryLinkRelation,
    MemoryStatus,
    SensitivityLevel,
)


class MemoryItemDto(BaseModel):
    id: str
    kind: MemoryKind
    title: str
    content: str
    source: str
    epistemic_status: EpistemicStatus
    confidence: float
    importance: float
    sensitivity: SensitivityLevel
    status: MemoryStatus
    project_id: str | None = None
    conversation_id: str | None = None
    source_message_id: str | None = None
    supersedes_id: str | None = None
    superseded_by_id: str | None = None
    valid_from: str | None = None
    valid_until: str | None = None
    event_date: str | None = None
    tags: list[str] = Field(default_factory=list)
    access_count: int = 0
    last_accessed_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    score: float | None = None
    match_reason: str | None = None


class MemoryCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: MemoryKind = "personal"
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1)
    source: str = Field(default="Inserimento manuale", max_length=200)
    epistemic_status: EpistemicStatus = "stated_fact"
    confidence: float = Field(default=0.92, ge=0.0, le=1.0)
    importance: float = Field(default=0.72, ge=0.0, le=1.0)
    sensitivity: SensitivityLevel | None = None
    project_id: str | None = None
    valid_from: str | None = None
    valid_until: str | None = None
    event_date: str | None = None
    tags: list[str] = Field(default_factory=list)
    supersedes_id: str | None = None


class MemoryUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: MemoryKind | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)
    content: str | None = Field(default=None, min_length=1)
    source: str | None = Field(default=None, max_length=200)
    epistemic_status: EpistemicStatus | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    importance: float | None = Field(default=None, ge=0.0, le=1.0)
    sensitivity: SensitivityLevel | None = None
    status: MemoryStatus | None = None
    project_id: str | None = None
    valid_from: str | None = None
    valid_until: str | None = None
    event_date: str | None = None
    tags: list[str] | None = None


class MemoryLinkDto(BaseModel):
    id: str
    source_id: str
    target_id: str
    relation: MemoryLinkRelation
    weight: float
    reason: str | None = None
    created_at: datetime | None = None


class MemoryLinkCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str
    target_id: str
    relation: MemoryLinkRelation = "related_to"
    weight: float = Field(default=0.75, ge=0.0, le=1.0)
    reason: str | None = None


class MemoryPolicyUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_learn_enabled: bool | None = None
    auto_learn_categories: dict[str, bool] | None = None
    auto_extract_episodic: bool | None = None
    extraction_segment_chars: int | None = Field(default=None, ge=400, le=6000)
    allow_sensitive_auto_save: bool | None = None
    allow_sensitive_in_prompt: bool | None = None
    save_conversations: bool | None = None
    max_context_chars: int | None = Field(default=None, ge=400, le=24_000)
    embedding_model: str | None = Field(default=None, max_length=120)
    backup_retention: int | None = Field(default=None, ge=1, le=50)


class MemoryImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payload: dict[str, object]
    replace: bool = False


class MemoryRestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backup_name: str
