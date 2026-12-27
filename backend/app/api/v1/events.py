"""Endpoint SSE autenticato per eventi in tempo reale e riconnessione ``Last-Event-ID``."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import datetime, timezone

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from app.events.bus import EventBus

router = APIRouter(prefix="/events", tags=["events"])


def _get_bus(request: Request) -> EventBus:
    return request.app.state.event_bus


def _parse_last_event_id(header_value: str | None) -> int | None:
    if not header_value:
        return None
    cleaned = header_value.strip()
    if not cleaned:
        return None
    try:
        parsed = int(cleaned)
        return parsed if parsed >= 0 else None
    except ValueError:
        return None


def _parse_topics(raw_topics: str | None) -> frozenset[str] | None:
    if not raw_topics or not raw_topics.strip():
        return None
    allowed: set[str] = set()
    for part in raw_topics.split(","):
        cleaned = part.strip().lower()
        if cleaned and all(ch.isalnum() or ch in {"_", "-", "."} for ch in cleaned):
            allowed.add(cleaned)
    return frozenset(allowed) if allowed else None


def _format_control_sse(event_name: str, data: dict[str, object]) -> str:
    payload = json.dumps(
        {
            "event": event_name,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": data,
        },
        ensure_ascii=False,
    )
    return f"event: {event_name}\ndata: {payload}\n\n"


@router.get("/status")
async def get_events_status(request: Request) -> dict[str, object]:
    """Diagnostica sicura dello stato EventBus (senza contenuti né token)."""
    bus = _get_bus(request)
    return {
        "instance_id": request.app.state.auth_manager.instance_id,
        **bus.stats(),
    }


@router.get("")
async def stream_events(
    request: Request,
    topics: str | None = Query(default=None, max_length=256),
) -> StreamingResponse:
    """Apre uno stream Server-Sent Events autenticato con supporto ``Last-Event-ID``."""
    bus = _get_bus(request)
    auth_manager = request.app.state.auth_manager
    last_event_id = _parse_last_event_id(request.headers.get("last-event-id"))
    topic_filter = _parse_topics(topics)
    heartbeat_seconds = float(getattr(request.app.state.settings, "sse_heartbeat_seconds", 15.0))

    subscription = bus.subscribe(last_event_id=last_event_id, topics=topic_filter)

    async def event_generator() -> AsyncIterator[str]:
        try:
            yield _format_control_sse(
                "stream.connected",
                {
                    "instance_id": auth_manager.instance_id,
                    "latest_event_id": subscription.latest_id,
                    "replayed_from": last_event_id,
                },
            )
            if subscription.gap_detected:
                yield _format_control_sse(
                    "stream.gap",
                    {
                        "requested_after_id": last_event_id,
                        "oldest_available_id": subscription.oldest_available_id,
                        "latest_event_id": subscription.latest_id,
                    },
                )

            while not bus.closed:
                if await request.is_disconnected():
                    break
                msg = await subscription.get(timeout=heartbeat_seconds)
                if msg is None:
                    if bus.closed or await request.is_disconnected():
                        break
                    yield ": heartbeat\n\n"
                    continue
                yield msg.to_sse()
        except (asyncio.CancelledError, GeneratorExit):
            return
        finally:
            subscription.close()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Content-Type-Options": "nosniff",
        },
    )
