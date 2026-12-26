"""Contratto astratto ``MemoryManager`` per JARVIS Personal Memory (V4).

Permette di integrare persistenza locale (SQLite + FTS5 + ricerca semantica),
rilevamento duplicati/contraddizioni, memoria temporale, collegamenti semantici,
correzioni e protezione dei dati sensibili senza riscrivere ``ChatService``,
``ModelProvider`` o gli endpoint ``/api/v1/chat``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

MemoryKind = Literal[
    "personal",
    "project",
    "conversational",
    "semantic",
    "temporal",
    "preference",
    "procedural",
    "episodic",
    "working",
]

ALL_MEMORY_KINDS: tuple[MemoryKind, ...] = (
    "personal",
    "preference",
    "project",
    "conversational",
    "semantic",
    "temporal",
    "procedural",
    "episodic",
    "working",
)

# Distinzione esplicita tra fatti dichiarati, preferenze, deduzioni, ipotesi e note temporanee.
EpistemicStatus = Literal[
    "stated_fact",
    "preference",
    "inference",
    "hypothesis",
    "temporary",
]

# Classificazione della sensibilità per filtrare cosa può entrare nel prompt.
SensitivityLevel = Literal["normal", "sensitive", "restricted"]

MemoryStatus = Literal["active", "superseded", "archived", "deleted"]

MemoryLinkRelation = Literal[
    "related_to",
    "supports",
    "contradicts",
    "supersedes",
    "part_of_project",
    "derived_from",
]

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
    importance: float = 0.6
    sensitivity: SensitivityLevel = "normal"
    status: MemoryStatus = "active"
    project_id: str | None = None
    conversation_id: str | None = None
    source_message_id: str | None = None
    supersedes_id: str | None = None
    superseded_by_id: str | None = None
    valid_from: str | None = None
    valid_until: str | None = None
    event_date: str | None = None
    tags: tuple[str, ...] = field(default_factory=tuple)
    access_count: int = 0
    last_accessed_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    score: float | None = None
    match_reason: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryLink:
    """Collegamento semantico/temporale esplicito tra due ricordi."""

    id: str
    source_id: str
    target_id: str
    relation: MemoryLinkRelation
    weight: float = 0.7
    reason: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class MemoryRetrievalRequest:
    """Richiesta di recupero ricordi pertinenti prima di chiamare il modello."""

    conversation_id: str
    query: str
    project_id: str | None = None
    kinds: tuple[MemoryKind, ...] = ALL_MEMORY_KINDS
    limit: int = 8
    include_sensitive: bool = False
    include_superseded: bool = False
    max_context_chars: int = 2400


@dataclass(frozen=True, slots=True)
class MemoryContext:
    """Risultato del recupero automatico pronto per essere inserito nel contesto."""

    items: tuple[MemoryRecord, ...] = field(default_factory=tuple)
    is_recall_query: bool = False
    recall_topic: str | None = None
    is_broad_profile: bool = False
    recent_conversation_snippets: tuple[str, ...] = field(default_factory=tuple)

    @property
    def total_count(self) -> int:
        """Numero totale di elementi di memoria (ricordi + estratti da altre chat)."""
        return len(self.items) + len(self.recent_conversation_snippets)

    def format_for_prompt(self) -> str:
        """Restituisce un blocco testuale compatto etichettato per il prompt."""
        if not self.items and not self.recent_conversation_snippets:
            if self.is_recall_query and self.recall_topic:
                return (
                    f"L'utente ha chiesto cosa ricordi su '{self.recall_topic}', "
                    "ma nella memoria personale locale non sono presenti ricordi pertinenti. "
                    "Dichiaralo chiaramente senza inventare informazioni."
                )
            return ""

        sections: list[str] = []
        if self.items:
            if self.is_recall_query:
                header = (
                    "L'utente ti sta chiedendo esplicitamente cosa ricordi. "
                    "Rispondi in modo fedele usando SOLO i ricordi elencati sotto, "
                    "senza inventare dettagli aggiuntivi (distinguendo stato attuale e storico):"
                )
            else:
                header = (
                    "Memoria personale locale persistente tra le conversazioni "
                    "(usala naturalmente se pertinente, senza inventare nulla oltre ciò che è scritto):"
                )
            lines = [header]
            for item in self.items:
                meta_parts = [
                    item.kind,
                    item.epistemic_status,
                    f"affidabilità={item.confidence:.2f}",
                    f"stato={item.status}",
                ]
                if item.event_date:
                    meta_parts.append(f"data={item.event_date}")
                if item.valid_until:
                    meta_parts.append(f"scadenza={item.valid_until}")
                if item.project_id:
                    meta_parts.append(f"progetto={item.project_id}")
                lines.append(
                    f"- [{' | '.join(meta_parts)}] {item.title}: {item.content} (fonte: {item.source})"
                )
            sections.append("\n".join(lines))

        if self.recent_conversation_snippets:
            snippet_lines = [
                "Estratti pertinenti da conversazioni precedenti (archivio locale separato):"
            ]
            for snippet in self.recent_conversation_snippets:
                snippet_lines.append(f"- {snippet}")
            sections.append("\n".join(snippet_lines))

        return "\n\n".join(sections)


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
    input_mode: Literal["text", "voice"] = "text"


class MemoryManager(ABC):
    """Porta astratta del Personal Memory System."""

    @property
    @abstractmethod
    def persistent(self) -> bool:
        """Indica se il gestore conserva realmente i ricordi tra le sessioni."""

    @abstractmethod
    async def retrieve_context(self, request: MemoryRetrievalRequest) -> MemoryContext:
        """Recupera i ricordi pertinenti per il messaggio corrente."""

    @abstractmethod
    async def record_turn(self, event: MemoryTurnEvent) -> None:
        """Registra/analizza un turno completato."""

    async def record_user_message(
        self,
        *,
        conversation_id: str,
        message_id: str,
        content: str,
        occurred_at: datetime,
        project_id: str | None = None,
        input_mode: Literal["text", "voice"] = "text",
        metadata: dict[str, object] | None = None,
    ) -> None:
        """Salva immediatamente il messaggio utente nell'archivio (prima della chiamata al modello)."""
        return None

    async def record_assistant_message(
        self,
        *,
        conversation_id: str,
        message_id: str,
        content: str,
        occurred_at: datetime,
        project_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> None:
        """Salva immediatamente la risposta di JARVIS (anche parziale in caso di interruzione)."""
        return None


class NoOpMemoryManager(MemoryManager):
    """Implementazione inattiva: non conserva né recupera alcun ricordo."""

    @property
    def persistent(self) -> bool:
        return False

    async def retrieve_context(self, request: MemoryRetrievalRequest) -> MemoryContext:
        return MemoryContext()

    async def record_turn(self, event: MemoryTurnEvent) -> None:
        return None
