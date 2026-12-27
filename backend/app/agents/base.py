"""Contratti base per agenti specializzati e task persistenti (JARVIS v0.4.0 F5)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

TaskStatus = Literal[
    "pending",
    "planning",
    "running",
    "waiting_approval",
    "paused",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
]

StepStatus = Literal[
    "pending",
    "running",
    "waiting_approval",
    "paused",
    "completed",
    "failed",
    "cancelled",
    "skipped",
]


@dataclass(frozen=True, slots=True)
class AgentSpec:
    """Definizione deterministica lato backend di un agente specializzato."""

    id: str
    name: str
    role: str
    description: str
    allowed_tools: tuple[str, ...]
    routing_hint: str  # general | reasoning | coding | fast | analysis
    max_risk_ceiling: Literal["low", "medium", "high"] = "medium"
    handles_external_data: bool = False
    capabilities: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self, *, active_tasks: int = 0, status: str = "idle") -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "role": self.role,
            "description": self.description,
            "allowed_tools": list(self.allowed_tools),
            "routing_hint": self.routing_hint,
            "max_risk_ceiling": self.max_risk_ceiling,
            "handles_external_data": self.handles_external_data,
            "capabilities": list(self.capabilities),
            "active_tasks": active_tasks,
            "status": status,
        }
