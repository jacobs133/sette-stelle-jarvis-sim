"""Schemi Pydantic v2 per gli endpoint /api/v1/router/*."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.routing.base import InputMode, RouterMode, TaskCategory


class HardwareSnapshotSchema(BaseModel):
    ram_total_gb: float | None = None
    ram_used_gb: float | None = None
    ram_available_gb: float | None = None
    cpu_percent: float | None = None
    gpu_name: str | None = None
    gpu_vendor: str | None = None
    gpu_percent: float | None = None
    vram_total_gb: float | None = None
    vram_used_gb: float | None = None
    vram_available_gb: float | None = None
    detection_source: str = "unavailable"
    notes: list[str] = Field(default_factory=list)
    captured_at: str


class ModelProfileSchema(BaseModel):
    name: str
    provider: str = "ollama"
    model_id: str | None = None
    family: str = "unknown"
    size_bytes: int | None = None
    parameter_billions: float | None = None
    quantization: str | None = None
    estimated_vram_gb: float
    context_length: int
    loaded_in_vram: bool = False
    available: bool = True
    capabilities: list[str] = Field(default_factory=list)
    quality_tier: float
    speed_tier: float
    reasoning_tier: float
    coding_tier: float
    multimodal: bool = False
    supports_tools: bool = False
    unavailable_reason: str | None = None


class ModelCandidateScoreSchema(BaseModel):
    model: str
    total_score: float
    task_fit: float
    quality_score: float
    reasoning_score: float
    context_fit: float
    hardware_fit: float
    latency_score: float
    stickiness_bonus: float
    loaded_in_vram: bool
    estimated_vram_gb: float
    fits_vram: bool | None = None
    fits_ram: bool | None = None
    disqualified: bool = False
    note: str = ""


class TaskClassificationSchema(BaseModel):
    category: TaskCategory
    category_label: str
    complexity: float
    requires_reasoning: bool
    requires_code: bool
    context_chars: int
    input_mode: InputMode
    memory_items_count: int
    confidence: float
    signals: list[str] = Field(default_factory=list)


class RoutingDecisionSchema(BaseModel):
    selected_model: str
    provider: str
    mode: RouterMode
    classification: TaskClassificationSchema
    reason: str
    selection_time_ms: float
    fallback_models: list[str] = Field(default_factory=list)
    candidates: list[ModelCandidateScoreSchema] = Field(default_factory=list)
    fallback_used: bool = False
    fallback_reason: str | None = None
    manual_model_unavailable: bool = False
    decided_at: str


class RouterConfigSchema(BaseModel):
    enabled: bool = True
    mode: RouterMode = "auto"
    manual_model: str | None = None
    speed_quality_bias: float = Field(default=0.5, ge=0.0, le=1.0)
    keep_loaded_preference: bool = True
    stickiness_margin: float = Field(default=0.06, ge=0.0, le=0.25)
    allow_manual_fallback: bool = True
    voice_prefer_speed: bool = True
    persisted: bool = False


class RouterConfigUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    mode: RouterMode | None = None
    manual_model: str | None = Field(default=None, max_length=120)
    speed_quality_bias: float | None = Field(default=None, ge=0.0, le=1.0)
    keep_loaded_preference: bool | None = None
    stickiness_margin: float | None = Field(default=None, ge=0.0, le=0.25)
    allow_manual_fallback: bool | None = None
    voice_prefer_speed: bool | None = None


class RoutingLogEntrySchema(BaseModel):
    id: str
    timestamp: str
    task_category: TaskCategory
    task_category_label: str
    complexity: float
    input_mode: InputMode
    mode: RouterMode
    selected_model: str
    provider: str
    alternatives: list[str] = Field(default_factory=list)
    reason: str
    selection_time_ms: float
    fallback_used: bool = False
    fallback_reason: str | None = None
    vram_available_gb: float | None = None
    ram_available_gb: float | None = None
    gpu_percent: float | None = None
    cpu_percent: float | None = None
    memory_items_count: int = 0


class RouterStatusResponse(BaseModel):
    config: RouterConfigSchema
    ollama_available: bool
    discovery_error: str | None = None
    models: list[ModelProfileSchema] = Field(default_factory=list)
    hardware: HardwareSnapshotSchema
    last_decision: RoutingDecisionSchema | None = None
    last_used_model: str | None = None
    checked_at: str


class RouterModelsResponse(BaseModel):
    ollama_available: bool
    error: str | None = None
    models: list[ModelProfileSchema] = Field(default_factory=list)
    checked_at: str


class RouterPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=10_000)
    history_chars: int = Field(default=0, ge=0, le=200_000)
    memory_items_count: int = Field(default=0, ge=0, le=100)
    is_memory_recall_query: bool = False
    input_mode: InputMode = "text"


class RouterLogsResponse(BaseModel):
    entries: list[RoutingLogEntrySchema] = Field(default_factory=list)
    total: int = 0


class RouterClearLogsResponse(BaseModel):
    cleared: bool = True
    status: Literal["ok"] = "ok"
