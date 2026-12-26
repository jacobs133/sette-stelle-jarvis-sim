"""Interfaccia astratta ModelProvider per isolare il Core dai runtime AI locali.

Qualsiasi runtime futuro (es. llama.cpp, vLLM locale, LM Studio) deve
implementare ``ModelProvider`` senza modificare ``ChatService`` o gli endpoint.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal

ProviderReadiness = Literal["ollama_unreachable", "model_missing", "model_ready"]


@dataclass(frozen=True, slots=True)
class ProviderMessage:
    """Messaggio indipendente dal formato specifico di un singolo provider."""

    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class ProviderHealth:
    """Risultato reale della verifica verso un runtime AI locale."""

    provider: str
    status: ProviderReadiness
    available: bool
    model_available: bool
    configured_model: str
    installed_models: list[str] = field(default_factory=list)
    message: str = ""


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    """Richiesta di generazione normalizzata inviata dal Core al provider."""

    messages: list[ProviderMessage]
    model: str | None = None
    conversation_id: str | None = None
    temperature: float | None = None
    num_ctx: int | None = None


@dataclass(frozen=True, slots=True)
class GenerationResult:
    """Risultato completo della generazione (modalità non-streaming di Fase 1)."""

    text: str
    provider: str
    model: str
    duration_ms: int


class ModelProvider(ABC):
    """Contratto astratto per un provider di modelli AI locali."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Identificativo stabile del provider (es. 'ollama')."""

    @abstractmethod
    async def check_health(self) -> ProviderHealth:
        """Verifica la raggiungibilità del runtime e la presenza del modello."""

    @abstractmethod
    async def list_models(self) -> list[str]:
        """Restituisce i nomi dei modelli installati localmente."""

    @abstractmethod
    async def generate(self, request: GenerationRequest) -> GenerationResult:
        """Genera una risposta completa in blocco unico."""

    @abstractmethod
    def stream(self, request: GenerationRequest) -> AsyncIterator[str]:
        """Restituisce in streaming incrementale i soli chunk di testo destinati all'utente.

        Eventuali campi interni di ragionamento (es. ``thinking``) devono essere
        filtrati dal provider e la chiusura dell'iteratore deve interrompere la
        richiesta sottostante verso il runtime locale.
        """
