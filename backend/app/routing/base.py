"""Contratti e tipi condivisi per l'Intelligent Model Router di JARVIS (v0.3.0).

Progettato con porte astratte per future estensioni:
- Modelli multimodali (vision/audio)
- Agenti specializzati e orchestrazione multi-step
- Strumenti esterni / function calling
- Provider locali alternativi (llama.cpp, vLLM, LM Studio)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

RouterMode = Literal["auto", "speed", "quality", "manual"]

TaskCategory = Literal[
    "simple_conversation",
    "general_knowledge",
    "complex_reasoning",
    "mathematics",
    "programming",
    "code_analysis",
    "summarization",
    "memory_recall",
    "creative_writing",
    "technical_analysis",
    "multistep_tasks",
]

InputMode = Literal["text", "voice"]

ModelCapability = Literal[
    "general",
    "fast",
    "reasoning",
    "coding",
    "math",
    "writing",
    "multimodal",
    "tools",
    "summarization",
]

TASK_CATEGORY_LABELS: dict[TaskCategory, str] = {
    "simple_conversation": "Conversazione semplice",
    "general_knowledge": "Conoscenza generale",
    "complex_reasoning": "Ragionamento complesso",
    "mathematics": "Matematica",
    "programming": "Programmazione",
    "code_analysis": "Analisi codice",
    "summarization": "Riassunto",
    "memory_recall": "Richiamo memoria",
    "creative_writing": "Scrittura creativa",
    "technical_analysis": "Analisi tecnica",
    "multistep_tasks": "Attività multi-step",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class HardwareSnapshot:
    """Rilevamento vendor-agnostic delle risorse locali (tutti i campi opzionali)."""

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
    notes: list[str] = field(default_factory=list)
    captured_at: str = field(default_factory=utc_now_iso)


@dataclass(frozen=True, slots=True)
class ModelProfile:
    """Profilo dinamico di un modello rilevato sul runtime locale."""

    name: str
    provider: str = "ollama"
    model_id: str | None = None
    family: str = "unknown"
    size_bytes: int | None = None
    parameter_billions: float | None = None
    quantization: str | None = None
    estimated_vram_gb: float = 6.0
    context_length: int = 8192
    loaded_in_vram: bool = False
    available: bool = True
    capabilities: tuple[ModelCapability, ...] = ("general",)
    quality_tier: float = 0.6  # [0.0, 1.0]
    speed_tier: float = 0.6  # [0.0, 1.0]
    reasoning_tier: float = 0.55  # [0.0, 1.0]
    coding_tier: float = 0.55  # [0.0, 1.0]
    multimodal: bool = False
    supports_tools: bool = False
    unavailable_reason: str | None = None


@dataclass(frozen=True, slots=True)
class TaskClassification:
    """Risultato della classificazione locale leggera di una richiesta."""

    category: TaskCategory
    complexity: float  # [0.0, 1.0]
    requires_reasoning: bool
    requires_code: bool
    context_chars: int
    input_mode: InputMode = "text"
    memory_items_count: int = 0
    confidence: float = 0.6
    signals: tuple[str, ...] = ()
    requires_vision: bool = False


@dataclass(frozen=True, slots=True)
class ModelCandidateScore:
    """Punteggio dettagliato assegnato a un candidato durante la selezione."""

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
    fits_vram: bool | None
    fits_ram: bool | None
    disqualified: bool = False
    note: str = ""


@dataclass(frozen=True, slots=True)
class RouterConfig:
    """Preferenze persistenti dell'utente per l'Intelligent Model Router."""

    enabled: bool = True
    mode: RouterMode = "auto"
    manual_model: str | None = None
    speed_quality_bias: float = 0.5  # 0.0 = max velocità, 1.0 = max qualità
    keep_loaded_preference: bool = True
    stickiness_margin: float = 0.06
    allow_manual_fallback: bool = True
    voice_prefer_speed: bool = True


@dataclass(frozen=True, slots=True)
class RoutingDecision:
    """Decisione completa restituita dal router al servizio conversazionale."""

    selected_model: str
    provider: str
    mode: RouterMode
    classification: TaskClassification
    reason: str
    selection_time_ms: float
    fallback_models: tuple[str, ...] = ()
    candidates: tuple[ModelCandidateScore, ...] = ()
    fallback_used: bool = False
    fallback_reason: str | None = None
    manual_model_unavailable: bool = False
    hardware: HardwareSnapshot | None = None
    decided_at: str = field(default_factory=utc_now_iso)


@dataclass(frozen=True, slots=True)
class RoutingLogEntry:
    """Voce di log priva di dati sensibili (mai prompt, memorie o credenziali)."""

    id: str
    timestamp: str
    task_category: TaskCategory
    complexity: float
    input_mode: InputMode
    mode: RouterMode
    selected_model: str
    provider: str
    alternatives: list[str]
    reason: str
    selection_time_ms: float
    fallback_used: bool
    fallback_reason: str | None
    vram_available_gb: float | None
    ram_available_gb: float | None
    gpu_percent: float | None
    cpu_percent: float | None
    memory_items_count: int


@dataclass(frozen=True, slots=True)
class DiscoverySnapshot:
    """Fotografia dei modelli disponibili rilevati da uno o più provider."""

    ollama_available: bool
    models: list[ModelProfile] = field(default_factory=list)
    error: str | None = None
    checked_at: str = field(default_factory=utc_now_iso)


class HardwareMonitor(ABC):
    """Porta astratta per il monitoraggio risorse (NVIDIA, AMD, Apple, CPU-only)."""

    @abstractmethod
    def snapshot(self, *, force_refresh: bool = False) -> HardwareSnapshot:
        """Restituisce lo stato hardware corrente senza sollevare eccezioni bloccanti."""


class ModelDiscoveryProvider(ABC):
    """Porta astratta per scoprire modelli locali su qualsiasi runtime futuro."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Nome stabile del provider (es. 'ollama', 'llama_cpp', 'vllm')."""

    @abstractmethod
    async def discover(self, *, force_refresh: bool = False) -> DiscoverySnapshot:
        """Rileva modelli installati, metadati e stato runtime."""
