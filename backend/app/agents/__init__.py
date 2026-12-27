"""Sistema Multi-Agente autonomo controllato e Task Engine persistente (JARVIS v0.4.0 F5)."""

from app.agents.base import AgentSpec
from app.agents.orchestrator import TaskOrchestrator
from app.agents.specialists import SPECIALIST_AGENTS, build_specialist_registry

__all__ = [
    "AgentSpec",
    "SPECIALIST_AGENTS",
    "TaskOrchestrator",
    "build_specialist_registry",
]
