"""Motore proattivo locale controllato dall'utente (JARVIS v0.4.0 F6).

Principi:
- Zero sorveglianza indiscriminata (nessuno screenshot o monitoraggio nascosto).
- Completamente disattivabile dall'utente in qualsiasi momento.
- Eventi reali persistiti in ``operations.db`` (``proactive_events``): promemoria,
  completamento/fallimento task, approvazioni in attesa, avvisi di sistema.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from app.events.bus import EventBus
from app.ops_store.repository import NoOpOperationsStore, OperationsStore


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ProactiveEngine:
    """Gestisce notifiche proattive e promemoria locali."""

    def __init__(
        self,
        *,
        ops_store: OperationsStore | NoOpOperationsStore,
        event_bus: EventBus | None = None,
        enabled: bool = True,
    ) -> None:
        self._ops = ops_store
        self._event_bus = event_bus
        self._lock = threading.RLock()
        self._enabled = enabled

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled: bool) -> bool:
        with self._lock:
            self._enabled = bool(enabled)
            return self._enabled

    def emit(
        self,
        *,
        category: str,
        title: str,
        message: str,
        reason: str,
        severity: str = "info",
        source: str = "system",
        task_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled and category not in {"security", "approval"}:
            return None
        ev = self._ops.insert_proactive_event(
            {
                "id": str(uuid.uuid4()),
                "category": category,
                "title": title,
                "message": message,
                "reason": reason,
                "severity": severity,
                "status": "unread",
                "source": source,
                "task_id": task_id,
                "metadata": dict(metadata or {}),
                "created_at": _utc_now_iso(),
            }
        )
        if self._event_bus is not None:
            try:
                self._event_bus.publish("proactive.event", ev)
            except Exception:
                pass
        return ev

    def list_events(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return self._ops.list_proactive_events(status=status, limit=limit)

    def unread_count(self) -> int:
        return len(self._ops.list_proactive_events(status="unread", limit=200))

    def mark_status(self, event_id: str, status: str) -> dict[str, Any] | None:
        clean = status.strip().lower()
        if clean not in {"read", "dismissed", "unread"}:
            raise ValueError(f"Stato notifica non valido: {status}")
        updated = self._ops.mark_proactive_event_status(event_id, clean)
        if updated and self._event_bus is not None:
            try:
                self._event_bus.publish("proactive.updated", {"id": event_id, "status": clean})
            except Exception:
                pass
        return updated

    def mark_all_read(self) -> int:
        unread = self._ops.list_proactive_events(status="unread", limit=200)
        count = 0
        for ev in unread:
            if self._ops.mark_proactive_event_status(ev["id"], "read") is not None:
                count += 1
        return count
