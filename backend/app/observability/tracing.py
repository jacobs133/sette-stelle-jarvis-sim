"""Structured Execution Tracing & Redaction per JARVIS v0.5.3.

Registra l'intero ciclo di vita di ogni richiesta utente e task autonomo:
request_received -> intent_recognized -> model_selected -> plan_generated ->
tool_selected -> tool_args -> permission_decision -> execution_start ->
tool_result -> observation -> verification -> recovery -> final_status.

Garanzie di privacy e sicurezza:
- Redige automaticamente token, password, chiavi, cookie, header Authorization
  e payload immagine base64 grezzi prima di salvare in memoria o su disco.
- Ring buffer thread-safe in RAM + sink JSONL opzionale su file locale.
- Zero dipendenze esterne (solo Python stdlib).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from collections import deque
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.trace")

CANONICAL_TRACE_EVENTS: tuple[str, ...] = (
    "request_received",
    "intent_recognized",
    "model_selected",
    "plan_generated",
    "tool_selected",
    "tool_args",
    "permission_decision",
    "execution_start",
    "tool_result",
    "observation",
    "verification",
    "recovery",
    "final_status",
)

_SENSITIVE_KEY_RE = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|authorization|bearer|cookie|session|"
    r"credential|private[_-]?key|image_base64|screenshot_base64|images|raw_png|png_bytes)",
    re.IGNORECASE,
)
_INLINE_SECRET_RES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-~+/]+=*"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(password|passwd|token|api[_-]?key|secret)\s*[:=]\s*['\"]?[^\s,'\";]{4,}"), r"\1=[REDACTED]"),
    (re.compile(r"data:image/[a-zA-Z0-9+.-]+;base64,[A-Za-z0-9+/=]{32,}"), "[IMAGE_DATA_REDACTED]"),
)

_current_request_id: ContextVar[str | None] = ContextVar("jarvis_request_id", default=None)
_current_task_id: ContextVar[str | None] = ContextVar("jarvis_task_id", default=None)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _truncate_str(value: str, max_len: int = 600) -> str:
    if len(value) <= max_len:
        return value
    return value[: max_len - 16] + "...[truncated]"


def redact_secrets(value: Any, *, _depth: int = 0) -> Any:
    """Rimuove segreti, credenziali, token e screenshot base64 grezzi da qualsiasi struttura."""
    if _depth > 6:
        return "[DEPTH_LIMIT]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"[BINARY:{len(value)} bytes]"
    if isinstance(value, str):
        # Blocco heuristico per stringhe base64 molto lunghe (es. PNG codificati).
        if len(value) > 1024 and re.fullmatch(r"[A-Za-z0-9+/=\r\n]+", value[:1024]):
            return f"[BASE64_REDACTED:{len(value)} chars]"
        redacted = value
        for pattern, replacement in _INLINE_SECRET_RES:
            redacted = pattern.sub(replacement, redacted)
        return _truncate_str(redacted, 600)
    if isinstance(value, Mapping):
        clean: dict[str, Any] = {}
        for idx, (raw_k, raw_v) in enumerate(value.items()):
            if idx >= 40:
                clean["__truncated_keys__"] = len(value) - idx
                break
            key = str(raw_k)
            if _SENSITIVE_KEY_RE.search(key):
                if isinstance(raw_v, (list, tuple)):
                    clean[key] = f"[REDACTED_LIST:{len(raw_v)}]"
                elif isinstance(raw_v, str) and key.lower() in {
                    "image_base64",
                    "screenshot_base64",
                    "raw_png",
                    "png_bytes",
                }:
                    clean[key] = f"[IMAGE_REDACTED:{len(raw_v)} chars]"
                else:
                    clean[key] = "[REDACTED]"
            else:
                clean[key] = redact_secrets(raw_v, _depth=_depth + 1)
        return clean
    if isinstance(value, (list, tuple, set)):
        seq = list(value)
        items = [redact_secrets(item, _depth=_depth + 1) for item in seq[:25]]
        if len(seq) > 25:
            items.append(f"...[{len(seq) - 25} more]")
        return items
    return _truncate_str(str(value), 300)


@dataclass(slots=True)
class TraceEvent:
    """Singolo evento strutturato all'interno di un ExecutionTrace."""

    event_id: str
    event_type: str
    timestamp: str
    component: str
    request_id: str
    task_id: str | None = None
    status: str = "ok"
    duration_ms: float | None = None
    summary: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "timestamp": self.timestamp,
            "component": self.component,
            "request_id": self.request_id,
            "task_id": self.task_id,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "summary": self.summary,
            "data": dict(self.data),
        }


@dataclass(slots=True)
class ExecutionTrace:
    """Traccia end-to-end di una singola richiesta o task."""

    request_id: str
    started_at: str
    updated_at: str
    channel: str = "chat"
    task_id: str | None = None
    conversation_id: str | None = None
    user_preview: str = ""
    final_status: str = "running"
    selected_model: str | None = None
    error: str | None = None
    events: list[TraceEvent] = field(default_factory=list)

    def to_summary_dict(self) -> dict[str, Any]:
        tools = []
        seen_tools: set[str] = set()
        for ev in self.events:
            if ev.event_type == "tool_selected":
                tname = str(ev.data.get("tool_name") or "").strip()
                if tname and tname not in seen_tools:
                    seen_tools.add(tname)
                    tools.append(tname)
        has_error = self.final_status in {"failed", "error", "denied"} or any(
            ev.status in {"error", "failed", "denied"} for ev in self.events
        )
        return {
            "request_id": self.request_id,
            "task_id": self.task_id,
            "conversation_id": self.conversation_id,
            "channel": self.channel,
            "user_preview": self.user_preview,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "final_status": self.final_status,
            "selected_model": self.selected_model,
            "error": self.error,
            "event_count": len(self.events),
            "tools_used": tools,
            "has_error": has_error,
        }

    def to_detail_dict(self) -> dict[str, Any]:
        out = self.to_summary_dict()
        out["events"] = [ev.to_dict() for ev in self.events]
        return out


class TraceStore:
    """Archivio thread-safe in memoria + JSONL opzionale delle tracce di esecuzione."""

    def __init__(
        self,
        *,
        max_traces: int = 200,
        max_events_per_trace: int = 120,
        jsonl_path: Path | None = None,
    ) -> None:
        self._max_traces = max(20, int(max_traces))
        self._max_events_per_trace = max(20, int(max_events_per_trace))
        self._jsonl_path = jsonl_path
        self._lock = threading.RLock()
        self._order: deque[str] = deque()
        self._traces: dict[str, ExecutionTrace] = {}

    def start_trace(
        self,
        *,
        request_id: str | None = None,
        task_id: str | None = None,
        conversation_id: str | None = None,
        channel: str = "chat",
        user_text: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> str:
        rid = (request_id or "").strip() or str(uuid.uuid4())
        now = _utc_now_iso()
        preview = str(redact_secrets(user_text.strip()[:160])) if user_text else ""
        with self._lock:
            existing = self._traces.get(rid)
            if existing is None:
                trace = ExecutionTrace(
                    request_id=rid,
                    started_at=now,
                    updated_at=now,
                    channel=channel,
                    task_id=task_id,
                    conversation_id=conversation_id,
                    user_preview=preview,
                )
                self._traces[rid] = trace
                self._order.append(rid)
                while len(self._order) > self._max_traces:
                    oldest = self._order.popleft()
                    self._traces.pop(oldest, None)
            else:
                if task_id and not existing.task_id:
                    existing.task_id = task_id
                if conversation_id and not existing.conversation_id:
                    existing.conversation_id = conversation_id
                if preview and not existing.user_preview:
                    existing.user_preview = preview
                existing.updated_at = now
        self.record(
            event_type="request_received",
            request_id=rid,
            task_id=task_id,
            component=channel,
            summary=f"Richiesta ricevuta ({channel})" + (f": {preview[:80]}" if preview else ""),
            data={"channel": channel, **dict(metadata or {})},
        )
        return rid

    def record(
        self,
        *,
        event_type: str,
        component: str,
        summary: str = "",
        request_id: str | None = None,
        task_id: str | None = None,
        status: str = "ok",
        duration_ms: float | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> TraceEvent | None:
        rid = (request_id or _current_request_id.get() or "").strip()
        if not rid:
            return None
        tid = (task_id or _current_task_id.get() or "").strip() or None
        now = _utc_now_iso()
        safe_data = redact_secrets(dict(data or {}))
        if not isinstance(safe_data, dict):
            safe_data = {"value": safe_data}
        safe_summary = str(redact_secrets(summary))[:320] if summary else ""
        ev = TraceEvent(
            event_id=str(uuid.uuid4()),
            event_type=str(event_type).strip() or "observation",
            timestamp=now,
            component=str(component).strip() or "backend",
            request_id=rid,
            task_id=tid,
            status=str(status).strip() or "ok",
            duration_ms=round(float(duration_ms), 2) if duration_ms is not None else None,
            summary=safe_summary,
            data=safe_data,
        )
        with self._lock:
            trace = self._traces.get(rid)
            if trace is None:
                trace = ExecutionTrace(
                    request_id=rid,
                    started_at=now,
                    updated_at=now,
                    task_id=tid,
                )
                self._traces[rid] = trace
                self._order.append(rid)
                while len(self._order) > self._max_traces:
                    oldest = self._order.popleft()
                    self._traces.pop(oldest, None)
            trace.updated_at = now
            if tid:
                trace.task_id = tid
            if ev.event_type == "model_selected":
                model_val = safe_data.get("model") or safe_data.get("selected_model")
                if isinstance(model_val, str) and model_val.strip():
                    trace.selected_model = model_val.strip()
            if ev.event_type == "final_status":
                final_val = safe_data.get("final_status") or status
                trace.final_status = str(final_val).strip() or trace.final_status
                err_val = safe_data.get("error")
                if isinstance(err_val, str) and err_val.strip():
                    trace.error = err_val.strip()[:300]
            elif status in {"error", "failed"} and not trace.error and safe_summary:
                trace.error = safe_summary[:300]
            if len(trace.events) < self._max_events_per_trace:
                trace.events.append(ev)

        self._persist_jsonl(ev)
        logger.debug(
            "trace:%s %s [%s] %s",
            ev.event_type,
            rid[:8],
            ev.status,
            safe_summary[:140],
        )
        return ev

    def _persist_jsonl(self, ev: TraceEvent) -> None:
        if self._jsonl_path is None:
            return
        try:
            self._jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            # Rotazione semplice se supera ~5 MB per evitare crescita indefinita.
            if self._jsonl_path.exists() and self._jsonl_path.stat().st_size > 5 * 1024 * 1024:
                backup = self._jsonl_path.with_suffix(".jsonl.1")
                try:
                    if backup.exists():
                        backup.unlink()
                    self._jsonl_path.replace(backup)
                except OSError:
                    pass
            with self._jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(ev.to_dict(), ensure_ascii=False) + "\n")
        except OSError:
            pass

    def list_traces(
        self,
        *,
        limit: int = 50,
        task_id: str | None = None,
        status: str | None = None,
        has_error: bool | None = None,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(self._max_traces, int(limit)))
        status_norm = status.strip().lower() if status else None
        tid_norm = task_id.strip() if task_id else None
        results: list[dict[str, Any]] = []
        with self._lock:
            for rid in reversed(self._order):
                trace = self._traces.get(rid)
                if trace is None:
                    continue
                if tid_norm and trace.task_id != tid_norm:
                    continue
                summary = trace.to_summary_dict()
                if status_norm and str(summary["final_status"]).lower() != status_norm:
                    continue
                if has_error is not None and bool(summary["has_error"]) != has_error:
                    continue
                results.append(summary)
                if len(results) >= safe_limit:
                    break
        return results

    def get_trace(self, request_id: str) -> dict[str, Any] | None:
        rid = (request_id or "").strip()
        if not rid:
            return None
        with self._lock:
            trace = self._traces.get(rid)
            return trace.to_detail_dict() if trace is not None else None

    def clear(self) -> int:
        with self._lock:
            count = len(self._traces)
            self._traces.clear()
            self._order.clear()
            return count

    def summary_stats(self) -> dict[str, Any]:
        with self._lock:
            total = len(self._traces)
            errors = 0
            running = 0
            succeeded = 0
            by_status: dict[str, int] = {}
            for trace in self._traces.values():
                st = str(trace.final_status or "unknown").lower()
                by_status[st] = by_status.get(st, 0) + 1
                if st in {"failed", "error", "denied"}:
                    errors += 1
                elif st == "running":
                    running += 1
                elif st in {"succeeded", "completed"}:
                    succeeded += 1
        return {
            "total_traces": total,
            "running": running,
            "succeeded": succeeded,
            "errors": errors,
            "by_status": by_status,
            "jsonl_enabled": self._jsonl_path is not None,
        }


_GLOBAL_STORE_LOCK = threading.Lock()
_GLOBAL_TRACE_STORE = TraceStore()


def set_trace_store(store: TraceStore) -> None:
    global _GLOBAL_TRACE_STORE
    with _GLOBAL_STORE_LOCK:
        _GLOBAL_TRACE_STORE = store


def get_trace_store() -> TraceStore:
    with _GLOBAL_STORE_LOCK:
        return _GLOBAL_TRACE_STORE


def get_current_request_id() -> str | None:
    return _current_request_id.get()


def get_current_task_id() -> str | None:
    return _current_task_id.get()


@contextmanager
def bind_trace_context(
    *,
    request_id: str | None = None,
    task_id: str | None = None,
) -> Iterator[None]:
    """Collega automaticamente request_id e task_id a tutte le chiamate annidate."""
    rid_token = _current_request_id.set(request_id) if request_id is not None else None
    tid_token = _current_task_id.set(task_id) if task_id is not None else None
    try:
        yield
    finally:
        if rid_token is not None:
            _current_request_id.reset(rid_token)
        if tid_token is not None:
            _current_task_id.reset(tid_token)


def record_trace_event(
    *,
    event_type: str,
    component: str,
    summary: str = "",
    request_id: str | None = None,
    task_id: str | None = None,
    status: str = "ok",
    duration_ms: float | None = None,
    data: Mapping[str, Any] | None = None,
) -> TraceEvent | None:
    """Helper veloce per emettere un evento verso lo store globale attivo."""
    return get_trace_store().record(
        event_type=event_type,
        component=component,
        summary=summary,
        request_id=request_id,
        task_id=task_id,
        status=status,
        duration_ms=duration_ms,
        data=data,
    )
