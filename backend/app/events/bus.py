"""EventBus asincrono locale per streaming SSE e notifiche di stato (JARVIS v0.4.0 F1).

Caratteristiche:
- ID eventi strettamente monotoni in un ring buffer limitato per supportare
  riconnessione SSE tramite ``Last-Event-ID``.
- Backpressure non bloccante: se un client lento satura la propria coda,
  l'evento più vecchio viene scartato senza bloccare produttori né backend.
- Redazione ricorsiva delle chiavi sensibili prima dell'inserimento nel buffer.
- Chiusura pulita (``close()``) che sblocca immediatamente gli stream SSE attivi.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.security.auth import redact_secrets

_SENSITIVE_KEYS = frozenset(
    {
        "token",
        "session_token",
        "access_token",
        "authorization",
        "jarvis_session_token",
        "password",
        "secret",
        "api_key",
        "private_key",
    }
)


def _sanitize_payload(value: Any, *, _depth: int = 0) -> Any:
    if _depth > 8:
        return "[TRUNCATED]"
    if isinstance(value, Mapping):
        clean: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str.strip().lower() in _SENSITIVE_KEYS:
                clean[key_str] = "[REDACTED]"
            else:
                clean[key_str] = _sanitize_payload(item, _depth=_depth + 1)
        return clean
    if isinstance(value, (list, tuple)):
        return [_sanitize_payload(item, _depth=_depth + 1) for item in value]
    if isinstance(value, str):
        return redact_secrets(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_secrets(str(value))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class EventMessage:
    """Messaggio strutturato pubblicato sull'EventBus e serializzabile in SSE."""

    id: int
    event: str
    data: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=_utc_now_iso)

    def to_sse(self) -> str:
        payload = json.dumps(
            {
                "id": self.id,
                "event": self.event,
                "timestamp": self.timestamp,
                "data": self.data,
            },
            ensure_ascii=False,
        )
        safe_event = self.event.replace("\r", "").replace("\n", "")
        return f"id: {self.id}\nevent: {safe_event}\ndata: {payload}\n\n"


class _Subscriber:
    __slots__ = ("queue", "topics", "loop", "dropped")

    def __init__(
        self,
        *,
        maxsize: int,
        topics: frozenset[str] | None,
        loop: asyncio.AbstractEventLoop | None,
    ) -> None:
        self.queue: asyncio.Queue[EventMessage | None] = asyncio.Queue(maxsize=maxsize)
        self.topics = topics
        self.loop = loop
        self.dropped = 0

    def matches(self, event_name: str) -> bool:
        if not self.topics:
            return True
        return any(event_name == topic or event_name.startswith(f"{topic}.") for topic in self.topics)

    def enqueue_nowait(self, message: EventMessage | None) -> None:
        if message is not None and not self.matches(message.event):
            return
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            # Backpressure non bloccante: scarta il messaggio più vecchio per mantenere i dati più recenti.
            try:
                old = self.queue.get_nowait()
                if old is not None:
                    self.dropped += 1
            except asyncio.QueueEmpty:
                pass
            try:
                self.queue.put_nowait(message)
            except asyncio.QueueFull:
                self.dropped += 1


class EventSubscription:
    """Handle di sottoscrizione con coda asincrona e chiusura idempotente."""

    def __init__(
        self,
        bus: EventBus,
        subscriber: _Subscriber,
        *,
        gap_detected: bool,
        oldest_available_id: int | None,
        latest_id: int,
    ) -> None:
        self._bus = bus
        self._subscriber = subscriber
        self._closed = False
        self.gap_detected = gap_detected
        self.oldest_available_id = oldest_available_id
        self.latest_id = latest_id

    @property
    def dropped_count(self) -> int:
        return self._subscriber.dropped

    async def get(self, timeout: float | None = None) -> EventMessage | None:
        """Restituisce il prossimo evento o ``None`` su chiusura/timeout."""
        if self._closed:
            return None
        try:
            if timeout is None:
                item = await self._subscriber.queue.get()
            else:
                item = await asyncio.wait_for(self._subscriber.queue.get(), timeout=timeout)
        except TimeoutError:
            return None
        return item

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._bus._unsubscribe(self._subscriber)


class EventBus:
    """Broker in-process thread-safe per eventi di runtime, task, sicurezza e sistema."""

    def __init__(
        self,
        *,
        max_history: int = 500,
        subscriber_queue_size: int = 128,
        max_subscribers: int = 32,
    ) -> None:
        self._lock = threading.RLock()
        self._history: deque[EventMessage] = deque(maxlen=max(10, max_history))
        self._subscriber_queue_size = max(8, subscriber_queue_size)
        self._max_subscribers = max(1, max_subscribers)
        self._subscribers: list[_Subscriber] = []
        self._next_id = 1
        self._total_published = 0
        self._total_dropped = 0
        self._closed = False

    @property
    def latest_event_id(self) -> int:
        with self._lock:
            return self._next_id - 1

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def stats(self) -> dict[str, int]:
        with self._lock:
            sub_dropped = sum(sub.dropped for sub in self._subscribers)
            return {
                "latest_event_id": self._next_id - 1,
                "buffered_events": len(self._history),
                "subscribers": len(self._subscribers),
                "total_published": self._total_published,
                "total_dropped": self._total_dropped + sub_dropped,
            }

    def publish(self, event: str, data: Mapping[str, Any] | None = None) -> EventMessage:
        """Pubblica un evento senza mai bloccare il chiamante."""
        clean_event = str(event).strip() or "system.event"
        sanitized_data = _sanitize_payload(dict(data)) if data else {}
        with self._lock:
            msg = EventMessage(id=self._next_id, event=clean_event, data=sanitized_data)
            self._next_id += 1
            self._total_published += 1
            self._history.append(msg)
            subscribers = list(self._subscribers)

        for sub in subscribers:
            if sub.loop is not None and not sub.loop.is_closed():
                try:
                    current_loop = asyncio.get_running_loop()
                except RuntimeError:
                    current_loop = None
                if current_loop is sub.loop:
                    sub.enqueue_nowait(msg)
                else:
                    try:
                        sub.loop.call_soon_threadsafe(sub.enqueue_nowait, msg)
                    except RuntimeError:
                        # Event loop chiuso durante shutdown: ignora in sicurezza.
                        pass
            else:
                sub.enqueue_nowait(msg)
        return msg

    def subscribe(
        self,
        *,
        last_event_id: int | None = None,
        topics: frozenset[str] | None = None,
    ) -> EventSubscription:
        """Sottoscrive un consumer SSE con replay opzionale degli eventi > ``last_event_id``."""
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        with self._lock:
            if len(self._subscribers) >= self._max_subscribers:
                raise RuntimeError("Numero massimo di sottoscrizioni SSE raggiunto.")
            sub = _Subscriber(
                maxsize=self._subscriber_queue_size,
                topics=topics,
                loop=loop,
            )
            oldest_id = self._history[0].id if self._history else None
            latest_id = self._next_id - 1
            gap_detected = False
            replay: list[EventMessage] = []

            if last_event_id is not None and last_event_id >= 0:
                if oldest_id is not None and last_event_id < oldest_id - 1:
                    gap_detected = True
                replay = [item for item in self._history if item.id > last_event_id]

            for item in replay:
                sub.enqueue_nowait(item)

            if self._closed:
                sub.enqueue_nowait(None)
            else:
                self._subscribers.append(sub)

        return EventSubscription(
            self,
            sub,
            gap_detected=gap_detected,
            oldest_available_id=oldest_id,
            latest_id=latest_id,
        )

    def _unsubscribe(self, subscriber: _Subscriber) -> None:
        with self._lock:
            if subscriber in self._subscribers:
                self._total_dropped += subscriber.dropped
                self._subscribers.remove(subscriber)

    def close(self) -> None:
        """Segnala chiusura a tutti gli stream SSE attivi senza bloccare."""
        with self._lock:
            self._closed = True
            subscribers = list(self._subscribers)
            self._subscribers.clear()
        for sub in subscribers:
            self._total_dropped += sub.dropped
            if sub.loop is not None and not sub.loop.is_closed():
                try:
                    sub.loop.call_soon_threadsafe(sub.enqueue_nowait, None)
                except RuntimeError:
                    pass
            else:
                sub.enqueue_nowait(None)
