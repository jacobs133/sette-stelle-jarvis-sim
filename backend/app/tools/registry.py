"""Registro centralizzato degli adattatori Tool con metadati reali (JARVIS v0.4.0 F3)."""

from __future__ import annotations

from typing import Any

from app.tools.base import ToolAdapter


class ToolRegistry:
    """Catalogo thread-safe di tool registrati per nome canonico."""

    def __init__(self) -> None:
        self._adapters: dict[str, ToolAdapter] = {}

    def register(self, adapter: ToolAdapter) -> None:
        name = adapter.spec.name.strip().lower()
        if not name:
            raise ValueError("Nome tool vuoto non consentito.")
        self._adapters[name] = adapter

    def get(self, name: str) -> ToolAdapter | None:
        return self._adapters.get(name.strip().lower())

    def names(self) -> list[str]:
        return sorted(self._adapters.keys())

    def list_catalog(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for name in sorted(self._adapters.keys()):
            adapter = self._adapters[name]
            spec = adapter.spec
            avail = adapter.availability()
            items.append(
                {
                    "name": spec.name,
                    "title": spec.title,
                    "description": spec.description,
                    "category": spec.category,
                    "scope": spec.scope,
                    "risk_level": spec.backend_risk_level,
                    "read_only": spec.read_only,
                    "idempotent": spec.idempotent,
                    "default_timeout_s": spec.default_timeout_s,
                    "produces_taint": list(spec.produces_taint),
                    "platform": spec.platform,
                    "parameters_schema": spec.parameters_schema,
                    "availability": avail.to_dict(),
                }
            )
        return items
