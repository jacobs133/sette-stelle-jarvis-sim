"""Modulo Intelligent Model Router per JARVIS v0.3.0."""

from app.routing.base import (
    DiscoverySnapshot,
    HardwareMonitor,
    HardwareSnapshot,
    InputMode,
    ModelCapability,
    ModelCandidateScore,
    ModelDiscoveryProvider,
    ModelProfile,
    RouterConfig,
    RouterMode,
    RoutingDecision,
    RoutingLogEntry,
    TASK_CATEGORY_LABELS,
    TaskCategory,
    TaskClassification,
)
from app.routing.classifier import classify_task
from app.routing.discovery import OllamaModelDiscovery
from app.routing.hardware import LocalHardwareMonitor, UnavailableHardwareMonitor
from app.routing.selector import ModelSelectionEngine
from app.routing.service import ModelRouterService

__all__ = [
    "DiscoverySnapshot",
    "HardwareMonitor",
    "HardwareSnapshot",
    "InputMode",
    "LocalHardwareMonitor",
    "ModelCapability",
    "ModelCandidateScore",
    "ModelDiscoveryProvider",
    "ModelProfile",
    "ModelRouterService",
    "ModelSelectionEngine",
    "OllamaModelDiscovery",
    "RouterConfig",
    "RouterMode",
    "RoutingDecision",
    "RoutingLogEntry",
    "TASK_CATEGORY_LABELS",
    "TaskCategory",
    "TaskClassification",
    "UnavailableHardwareMonitor",
    "classify_task",
]
