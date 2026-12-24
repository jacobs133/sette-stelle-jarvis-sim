"""Contratto astratto ``MemoryManager`` per il futuro JARVIS Personal Memory.

Permette di integrare persistenza locale (SQLite + FTS5 + ricerca semantica),
rilevamento duplicati/contraddizioni, correzioni e protezione dei dati sensibili
senza riscrivere ``ChatService``, ``ModelProvider`` o gli endpoint ``/api/v1/chat``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

MemoryKind = Literal[
    "episodic",
    "semantic",
    "preference",
    "project",
    "procedural",
    "working",
]

# Distinzione esplicita richiesta tra fatti dichiarati, deduzioni e ipotesi.
EpistemicStatus = Literal["stated_fact", "inference", "hypothesis"]

# Classificazione della sensibilità per filtrare cosa può entrare nel prompt.
SensitivityLevel = Literal["normal", "sensitive", "restricted"]

MessageRole = Literal["system", "user", "assistant"]


@dataclass(frozen=True, slots=True)
class MemoryRecord:
    """Rappresentazione strutturata di un singolo ricordo locale."""

    id: str
    kind: MemoryKind
    title: str
    content: str
    source: str
    epistemic_status: EpistemicStatus
    confidence: float
    sensitivity: SensitivityLevel = "normal"
    project_id: str | None = None
    conversation_id: str | None = None
    supersedes_id: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class MemoryRetrievalRequest:
    """Richiesta di recupero ricordi pertinenti prima di chiamare il modello."""

    conversation_id: str
    query: str
    project_id: str | None = None
    kinds: tuple[MemoryKind, ...] = (
        "preference",
        "project",
        "semantic",
        "procedural",
        "episodic",
        "working",
    )
    limit: int = 8
    include_sensitive: bool = False


@dataclass(frozen=True, slots=True)
class MemoryContext:
    """Risultato del recupero automatico pronto per essere inserito nel contesto."""

    items: tuple[MemoryRecord, ...] = field(default_factory=tuple)

    def format_for_prompt(self) -> str:
        """Restituisce un blocco testuale compatto etichettato per il prompt."""
        if not self.items:
            return ""
        lines = [
            "Contesto di memoria personale locale (verifica sempre affidabilità e provenienza):"
        ]
        for item in self.items:
            lines.append(
                f"- [{item.kind} | {item.epistemic_status} | affidabilità={item.confidence:.2f}] "
                f"{item.title}: {item.content}"
            )
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class MemoryTurnEvent:
    """Singolo turno conversazionale passato al MemoryManager dopo la risposta."""

    conversation_id: str
    user_message_id: str
    user_content: str
    assistant_message_id: str
    assistant_content: str
    occurred_at: datetime
    project_id: str | None = None
    provider: str | None = None
    model: str | None = None


class MemoryManager(ABC):
    """Porta astratta del Personal Memory System.

    Le implementazioni future (es. ``SQLiteMemoryManager``) gestiranno:
    - persistenza locale nelle 6 categorie di memoria;
    - ricerca ibrida (full-text + semantica);
    - rilevamento di informazioni nuove, duplicate o contraddittorie;
    - aggiornamento tramite catena di sostituzione (``supersedes_id``);
    - visualizzazione, modifica, esportazione, eliminazione e tutela dati sensibili.
    """

    @property
    @abstractmethod
    def persistent(self) -> bool:
        """Indica se il gestore conserva realmente i ricordi tra le sessioni."""

    @abstractmethod
    async def retrieve_context(self, request: MemoryRetrievalRequest) -> MemoryContext:
        """Recupera i ricordi pertinenti per il messaggio corrente."""

    @abstractmethod
    async def record_turn(self, event: MemoryTurnEvent) -> None:
        """Registra/analizza un turno completato (ingestione futura asincrona)."""


class NoOpMemoryManager(MemoryManager):
    """Implementazione inattiva di Fase 1: non conserva né recupera alcun ricordo."""

    @property
    def persistent(self) -> bool:
        return False

    async def retrieve_context(self, request: MemoryRetrievalRequest) -> MemoryContext:
        return MemoryContext()

    async def record_turn(self, event: MemoryTurnEvent) -> None:
        return None
