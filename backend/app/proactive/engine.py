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
from datetime import datetime, timedelta, timezone
from typing import Any

from app.events.bus import EventBus
from app.ops_store.repository import NoOpOperationsStore, OperationsStore


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


class ProactiveEngine:
    """Gestisce notifiche proattive, timer, promemoria temporizzati e monitoraggio download locali."""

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

    def schedule_timer(
        self,
        *,
        title: str,
        seconds: int,
        message: str = "",
    ) -> dict[str, Any]:
        safe_s = max(1, min(7 * 86400, int(seconds)))
        due = (_utc_now() + timedelta(seconds=safe_s)).isoformat()
        item = self._ops.insert_scheduled_item(
            {
                "id": str(uuid.uuid4()),
                "kind": "timer",
                "title": title.strip()[:200] or f"Timer ({safe_s}s)",
                "message": message.strip()[:1000] or f"Timer scaduto dopo {safe_s} secondi.",
                "status": "scheduled",
                "due_at": due,
                "metadata": {"duration_seconds": safe_s},
                "created_at": _utc_now_iso(),
            }
        )
        if self._event_bus is not None:
            try:
                self._event_bus.publish("proactive.scheduled", item)
            except Exception:
                pass
        return item

    def schedule_reminder(
        self,
        *,
        title: str,
        message: str,
        due_at: str | None = None,
    ) -> dict[str, Any]:
        item = self._ops.insert_scheduled_item(
            {
                "id": str(uuid.uuid4()),
                "kind": "reminder",
                "title": title.strip()[:200],
                "message": message.strip()[:1000],
                "status": "scheduled",
                "due_at": due_at or _utc_now_iso(),
                "created_at": _utc_now_iso(),
            }
        )
        if self._event_bus is not None:
            try:
                self._event_bus.publish("proactive.scheduled", item)
            except Exception:
                pass
        return item

    def watch_downloads(self, *, filename_hint: str, title: str | None = None) -> dict[str, Any]:
        hint = (filename_hint or "").strip()[:160]
        if not hint:
            raise ValueError("Specificare il nome o frammento del file da monitorare.")
        item = self._ops.insert_scheduled_item(
            {
                "id": str(uuid.uuid4()),
                "kind": "download_watch",
                "title": (title or f"Download: {hint}")[:200],
                "message": f"In attesa del completamento di '{hint}' nei download isolati.",
                "status": "scheduled",
                "target_ref": hint,
                "created_at": _utc_now_iso(),
            }
        )
        return item

    def list_scheduled(self, *, status: str | None = None, kind: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        return self._ops.list_scheduled_items(status=status, kind=kind, limit=limit)

    def cancel_scheduled(self, item_id: str) -> dict[str, Any] | None:
        return self._ops.update_scheduled_item(item_id, status="cancelled")

    def poll_due_items(self, *, browser_adapter: Any | None = None, now: datetime | None = None) -> list[dict[str, Any]]:
        """Controlla timer/promemoria scaduti e download completati generando eventi reali."""
        ref_now = now or _utc_now()
        scheduled = self._ops.list_scheduled_items(status="scheduled", limit=200)
        fired: list[dict[str, Any]] = []
        downloads: list[dict[str, Any]] = []
        if browser_adapter is not None and hasattr(browser_adapter, "list_downloads"):
            try:
                downloads = list(browser_adapter.list_downloads() or [])
            except Exception:
                downloads = []

        for item in scheduled:
            kind = str(item.get("kind") or "")
            if kind in {"timer", "reminder"}:
                due_dt = _parse_iso(item.get("due_at"))
                if due_dt is not None and due_dt <= ref_now:
                    updated = self._ops.update_scheduled_item(
                        item["id"],
                        status="triggered",
                        triggered_at=ref_now.isoformat(),
                    )
                    if updated is not None:
                        ev = self.emit(
                            category=kind,
                            title=item["title"],
                            message=item["message"] or item["title"],
                            reason=f"{'Timer' if kind == 'timer' else 'Promemoria'} scaduto",
                            severity="info",
                            source="scheduler",
                            metadata={"scheduled_id": item["id"]},
                        )
                        fired.append({"item": updated, "event": ev})
            elif kind == "download_watch" and downloads:
                hint = str(item.get("target_ref") or "").strip().lower()
                if not hint:
                    continue
                match = next(
                    (
                        d
                        for d in downloads
                        if isinstance(d, dict)
                        and hint in str(d.get("name") or "").lower()
                        and not bool(d.get("in_progress"))
                    ),
                    None,
                )
                if match is not None:
                    updated = self._ops.update_scheduled_item(
                        item["id"],
                        status="completed",
                        triggered_at=ref_now.isoformat(),
                        metadata={"file": match},
                    )
                    if updated is not None:
                        ev = self.emit(
                            category="download",
                            title=f"Download completato: {match.get('name')}",
                            message=f"File pronto ({match.get('size_bytes', 0)} byte).",
                            reason="Monitoraggio download completato",
                            severity="info",
                            source="download_watcher",
                            metadata={"scheduled_id": item["id"], "file": match},
                        )
                        fired.append({"item": updated, "event": ev})
        return fired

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
