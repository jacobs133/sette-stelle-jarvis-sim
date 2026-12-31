"""Interfaccia astratta ModelProvider per isolare il Core dai runtime AI locali.

Qualsiasi runtime futuro (es. llama.cpp, vLLM locale, LM Studio) deve
implementare ``ModelProvider`` senza modificare ``ChatService`` o gli endpoint.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal

ProviderReadiness = Literal["ollama_unreachable", "model_missing", "model_ready"]


@dataclass(frozen=True, slots=True)
class ProviderToolCall:
    """Invocazione tool strutturata restituita dal modello (native tool calling)."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    call_id: str | None = None


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    """Capacità reali rilevate dal runtime locale per un modello specifico."""

    model: str
    capabilities: tuple[str, ...] = ()
    supports_vision: bool = False
    supports_tools: bool = False
    supports_thinking: bool = False
    family: str = "unknown"
    parameter_size: str | None = None
    context_length: int | None = None
    source: str = "unknown"


@dataclass(frozen=True, slots=True)
class ProviderMessage:
    """Messaggio indipendente dal formato specifico di un singolo provider."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str
    images: tuple[str, ...] = ()
    tool_calls: tuple[ProviderToolCall, ...] = ()
    tool_name: str | None = None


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
    tools: list[dict[str, Any]] | None = None
    response_format: str | dict[str, Any] | None = None
    think: bool | None = None


@dataclass(frozen=True, slots=True)
class GenerationResult:
    """Risultato completo della generazione (supporta testo e tool_calls nativi)."""

    text: str
    provider: str
    model: str
    duration_ms: int
    tool_calls: tuple[ProviderToolCall, ...] = ()


@dataclass(frozen=True, slots=True)
class ProviderStreamEvent:
    """Evento tipizzato restituito dallo streaming nativo (testo, tool_calls o completamento)."""

    kind: Literal["text", "tool_calls", "done"]
    text: str = ""
    tool_calls: tuple[ProviderToolCall, ...] = ()
    model: str = ""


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

    async def show_model(self, model_name: str) -> ModelCapabilities:
        """Restituisce le capacità reali di un modello (override consigliato dai provider)."""
        return ModelCapabilities(model=model_name, source="unsupported")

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

    def stream_events(self, request: GenerationRequest) -> AsyncIterator[ProviderStreamEvent]:
        """Streaming strutturato che trasporta anche ``tool_calls`` accumulati.

        L'implementazione predefinita adatta ``stream()`` per compatibilità con i provider testuali.
        """

        async def _wrap() -> AsyncIterator[ProviderStreamEvent]:
            async for chunk in self.stream(request):
                if chunk:
                    yield ProviderStreamEvent(kind="text", text=chunk, model=request.model or "")
            yield ProviderStreamEvent(kind="done", model=request.model or "")

        return _wrap()
