"""Contratti base per agenti specializzati, orchestrazione intelligente e task persistenti (JARVIS v0.4.3)."""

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

StrategyMode = Literal[
    "direct",
    "single_specialist",
    "multi_specialist",
    "full_plan",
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
    system_prompt: str = ""
    objectives: tuple[str, ...] = field(default_factory=tuple)
    collaboration_rules: tuple[str, ...] = field(default_factory=tuple)
    output_format: str = "structured_summary"
    timeout_seconds: float = 90.0

    def to_dict(
        self,
        *,
        active_tasks: int = 0,
        status: str = "idle",
        runtime_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        meta = runtime_meta or {}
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
            "system_prompt": self.system_prompt,
            "objectives": list(self.objectives),
            "collaboration_rules": list(self.collaboration_rules),
            "output_format": self.output_format,
            "timeout_seconds": self.timeout_seconds,
            "active_tasks": active_tasks,
            "status": status,
            "current_task": meta.get("current_task"),
            "current_model": meta.get("current_model"),
            "last_activity_at": meta.get("last_activity_at"),
            "last_result": meta.get("last_result"),
            "completed_count": int(meta.get("completed_count") or 0),
            "failed_count": int(meta.get("failed_count") or 0),
            "recent_history": list(meta.get("recent_history") or []),
        }


@dataclass(frozen=True, slots=True)
class StrategyDecision:
    """Decisione automatica dell'Intelligent Agent Orchestrator sul team minimo."""

    mode: StrategyMode
    selected_agents: tuple[str, ...]
    reason: str
    parallel_groups: tuple[tuple[str, ...], ...] = field(default_factory=tuple)
    requires_verification: bool = False
    estimated_risk: Literal["low", "medium", "high"] = "low"
    steps: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "selected_agents": list(self.selected_agents),
            "reason": self.reason,
            "parallel_groups": [list(g) for g in self.parallel_groups],
            "requires_verification": self.requires_verification,
            "estimated_risk": self.estimated_risk,
            "step_count": len(self.steps),
        }
