"""Contratti base, normalizzazione errori e metadati per gli adattatori Tool (JARVIS v0.4.0 F3)."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.security.auth import redact_secrets
from app.security.permissions import RiskLevel, resolve_operation_spec


class ToolExecutionError(RuntimeError):
    """Errore strutturato e normalizzato prodotto da un tool."""

    def __init__(self, message: str, *, code: str = "tool_error", retryable: bool = False) -> None:
        super().__init__(message)
        self.message = redact_secrets(message)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class ToolAvailability:
    """Stato reale di disponibilità del tool sul sistema corrente."""

    available: bool
    reason: str = ""
    platform: str = "all"

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "reason": self.reason,
            "platform": self.platform,
        }


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Descrizione dichiarativa di un tool (il rischio reale viene sempre dal backend)."""

    name: str
    title: str
    description: str
    category: str
    parameters_schema: dict[str, Any] = field(default_factory=dict)
    read_only: bool = False
    idempotent: bool = True
    default_timeout_s: float = 20.0
    produces_taint: tuple[str, ...] = ()
    platform: str = "all"

    @property
    def backend_risk_level(self) -> RiskLevel:
        return resolve_operation_spec(self.name).risk_level

    @property
    def scope(self) -> str:
        return resolve_operation_spec(self.name).scope


@dataclass(frozen=True, slots=True)
class ToolContext:
    """Contesto di esecuzione fornito dal ``ToolExecutionEngine``."""

    actor: str = "user_ui"
    agent_id: str = "jarvis"
    task_id: str | None = None
    step_id: str | None = None
    approval_id: str | None = None
    tainted: bool = False
    taint_sources: tuple[str, ...] = ()
    canonical_path: str | None = None
    cancel_event: asyncio.Event | None = None
    timeout_s: float = 20.0


@dataclass(slots=True)
class ToolResult:
    """Esito uniforme di ogni invocazione tool."""

    ok: bool
    tool_name: str
    status: str  # succeeded | failed | denied | awaiting_approval | unavailable | cancelled | timeout | kill_switch_active
    summary: str
    data: Any = None
    error: str | None = None
    error_code: str | None = None
    duration_ms: int = 0
    risk_level: RiskLevel = "high"
    tainted: bool = False
    taint_sources: tuple[str, ...] = ()
    approval_id: str | None = None
    requires_ui_confirmation: bool = False
    canonical_path: str | None = None
    invocation_id: str | None = None
    cancelled: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "tool_name": self.tool_name,
            "status": self.status,
            "summary": redact_secrets(self.summary),
            "data": self.data,
            "error": redact_secrets(self.error) if self.error else None,
            "error_code": self.error_code,
            "duration_ms": self.duration_ms,
            "risk_level": self.risk_level,
            "tainted": self.tainted,
            "taint_sources": list(self.taint_sources),
            "approval_id": self.approval_id,
            "requires_ui_confirmation": self.requires_ui_confirmation,
            "canonical_path": self.canonical_path,
            "invocation_id": self.invocation_id,
            "cancelled": self.cancelled,
        }


class ToolAdapter(ABC):
    """Interfaccia astratta di un singolo tool controllato."""

    @property
    @abstractmethod
    def spec(self) -> ToolSpec:
        """Metadati del tool."""

    def availability(self) -> ToolAvailability:
        """Stato reale di disponibilità (override se dipende da OS/binari/librerie)."""
        return ToolAvailability(available=True, platform=self.spec.platform)

    def target_summary(self, args: Mapping[str, Any]) -> str:
        """Sintesi leggibile del bersaglio per audit e approvazioni UI."""
        for key in ("path", "source", "target", "url", "query", "command", "app", "pid", "memory_id"):
            val = args.get(key)
            if val is not None and str(val).strip():
                return redact_secrets(str(val).strip())[:300]
        return self.spec.name

    def target_path(self, args: Mapping[str, Any]) -> str | None:
        """Percorso primario da far validare al PathGuard, se presente."""
        path = args.get("path")
        if isinstance(path, str) and path.strip():
            return path.strip()
        return None

    def validate_args(self, args: Mapping[str, Any]) -> None:
        """Validazione strutturale prima della verifica permessi."""
        return None

    @abstractmethod
    async def execute(self, args: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
        """Esegue realmente il tool rispettando cancellazione e timeout."""
