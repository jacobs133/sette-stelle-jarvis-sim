"""Interfacce architetturali predisposte per la roadmap post-V4.

Nessuna implementazione fittizia o simulata: questi contratti isolano il Core
di JARVIS in modo che ogni capacità futura possa essere collegata senza
riscrivere ``ChatService``, ``SQLiteMemoryManager`` o l'app desktop Tauri.

Roadmap predisposta:
1. Intelligent Model Router (``ModelRouterPort``)
2. Agenti autonomi con permessi espliciti (``AgentPermissionPort``, ``ToolExecutionPort``)
3. Interazione controllata con OS/applicazioni (``OsInteractionPort``)
4. Navigazione Internet opzionale (``WebSearchPort``)
5. Wake word e conversazione continua (``WakeWordPort``)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal

TaskComplexity = Literal["simple", "moderate", "complex", "coding", "reasoning"]


@dataclass(frozen=True, slots=True)
class ModelRouteRequest:
    prompt_chars: int
    complexity_hint: TaskComplexity = "moderate"
    requires_low_latency: bool = False
    available_models: tuple[str, ...] = field(default_factory=tuple)
    free_vram_gb: float | None = None


@dataclass(frozen=True, slots=True)
class ModelRouteDecision:
    provider: str
    model: str
    reason: str


class ModelRouterPort(ABC):
    """Seleziona il modello locale più adatto per complessità, latenza e risorse."""

    @abstractmethod
    async def select_model(self, request: ModelRouteRequest) -> ModelRouteDecision:
        """Restituisce il provider e il modello locale consigliati."""


@dataclass(frozen=True, slots=True)
class PermissionGrant:
    scope: str
    allowed: bool
    requires_confirmation: bool = True
    reason: str = ""


class AgentPermissionPort(ABC):
    """Controlla e verifica i permessi espliciti degli agenti autonomi."""

    @abstractmethod
    async def check_permission(self, agent_id: str, action: str, target: str) -> PermissionGrant:
        """Determina se un agente può eseguire un'azione e se richiede conferma utente."""


@dataclass(frozen=True, slots=True)
class ToolInvocation:
    agent_id: str
    tool_name: str
    arguments: dict[str, object]
    approved_by_user: bool = False


@dataclass(frozen=True, slots=True)
class ToolResult:
    ok: bool
    output: str
    error: str | None = None


class ToolExecutionPort(ABC):
    """Esegue strumenti controllati solo dopo verifica dei permessi."""

    @abstractmethod
    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        """Esegue uno strumento autorizzato restituendo un esito strutturato."""


class OsInteractionPort(ABC):
    """Interazione futura e controllata con applicazioni e sistema operativo."""

    @abstractmethod
    async def list_capabilities(self) -> tuple[str, ...]:
        """Elenca le operazioni OS effettivamente autorizzate e disponibili."""

    @abstractmethod
    async def perform_action(self, action: str, params: dict[str, object]) -> ToolResult:
        """Esegue un'azione OS autorizzata."""


@dataclass(frozen=True, slots=True)
class WebSearchResult:
    title: str
    url: str
    snippet: str


class WebSearchPort(ABC):
    """Navigazione e ricerca Internet opzionale, rigorosamente opt-in."""

    @abstractmethod
    def is_enabled(self) -> bool:
        """Indica se l'utente ha esplicitamente abilitato l'accesso a Internet."""

    @abstractmethod
    async def search(self, query: str, *, limit: int = 5) -> list[WebSearchResult]:
        """Esegue una ricerca solo se abilitata dall'utente."""


class WakeWordPort(ABC):
    """Rilevamento locale di wake word per futura conversazione continua."""

    @abstractmethod
    def listen(self) -> AsyncIterator[str]:
        """Emette l'identificativo della wake word rilevata localmente."""

    @abstractmethod
    async def stop(self) -> None:
        """Interrompe immediatamente l'ascolto continuo."""
