"""Servizio append-only di Audit Log integrato con ``operations.db`` ed ``EventBus``.

Garanzie:
- Scrittura esclusivamente in append (nessuna modifica o cancellazione applicativa).
- Redazione automatica ricorsiva di segreti, token, password e chiavi private.
- Notifica real-time tramite ``EventBus`` senza mai esporre dati sensibili.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from app.events.bus import EventBus
from app.ops_store.repository import NoOpOperationsStore, OperationsStore
from app.security.auth import redact_secrets

logger = logging.getLogger("jarvis.audit")


class AuditService:
    """Interfaccia centralizzata di registrazione e consultazione audit trail."""

    def __init__(
        self,
        *,
        ops_store: OperationsStore | NoOpOperationsStore,
        event_bus: EventBus | None = None,
    ) -> None:
        self._ops_store = ops_store
        self._event_bus = event_bus

    def record(
        self,
        *,
        event_type: str,
        outcome: str,
        actor: str = "backend",
        severity: str = "info",
        task_id: str | None = None,
        target_summary: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        publish_event: bool = True,
    ) -> str:
        """Registra una voce append-only nell'audit log e notifica opzionalmente l'EventBus."""
        safe_type = event_type.strip() or "system.event"
        safe_outcome = outcome.strip() or "unknown"
        safe_actor = actor.strip() or "backend"
        safe_severity = severity.strip().lower()
        if safe_severity not in {"debug", "info", "warning", "error", "critical"}:
            safe_severity = "info"
        safe_target = redact_secrets(target_summary)[:400] if target_summary else None

        event_id = ""
        try:
            event_id = self._ops_store.record_audit_event(
                event_type=safe_type,
                outcome=safe_outcome,
                actor=safe_actor,
                severity=safe_severity,
                task_id=task_id,
                target_summary=safe_target,
                metadata=metadata,
            )
        except Exception:
            logger.warning(
                "Scrittura audit log non riuscita",
                extra={"event": "audit_write_error", "audit_type": safe_type},
            )

        if publish_event and self._event_bus is not None:
            try:
                self._event_bus.publish(
                    "security.audit",
                    {
                        "id": event_id,
                        "event_type": safe_type,
                        "severity": safe_severity,
                        "actor": safe_actor,
                        "outcome": safe_outcome,
                        "target_summary": safe_target,
                        "task_id": task_id,
                    },
                )
            except Exception:
                pass

        return event_id

    def query(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        event_type: str | None = None,
        severity: str | None = None,
        outcome: str | None = None,
        actor: str | None = None,
        task_id: str | None = None,
        search: str | None = None,
    ) -> list[dict[str, Any]]:
        """Consulta lo storico audit con filtri strutturati senza alterarlo."""
        query_fn = getattr(self._ops_store, "query_audit_events", None)
        if callable(query_fn):
            return query_fn(
                limit=limit,
                offset=offset,
                event_type=event_type,
                severity=severity,
                outcome=outcome,
                actor=actor,
                task_id=task_id,
                search=search,
            )
        return self._ops_store.list_audit_events(limit=limit, event_type=event_type)

    def summary(self) -> dict[str, Any]:
        """Restituisce aggregazioni di sola lettura sull'audit log."""
        summary_fn = getattr(self._ops_store, "audit_summary", None)
        if callable(summary_fn):
            return summary_fn()
        return {
            "total": 0,
            "by_severity": {},
            "by_outcome": {},
            "recent_violations": 0,
            "append_only": True,
        }
