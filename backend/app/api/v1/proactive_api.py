"""Endpoint API v1 autenticati per notifiche proattive e promemoria locali (JARVIS v0.4.0 F6)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.proactive.engine import ProactiveEngine

router = APIRouter(prefix="/proactive", tags=["proactive"])


class ProactiveToggleRequest(BaseModel):
    enabled: bool


class ReminderCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    message: str = Field(..., min_length=1, max_length=1000)
    severity: str = Field(default="info", pattern="^(info|warning|critical)$")


class StatusUpdateRequest(BaseModel):
    status: str = Field(..., pattern="^(read|dismissed|unread)$")


def _get_engine(request: Request) -> ProactiveEngine:
    eng = getattr(request.app.state, "proactive_engine", None)
    if eng is None:
        raise HTTPException(status_code=503, detail="ProactiveEngine non inizializzato.")
    return eng


@router.get("/events")
async def list_events(
    request: Request,
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    eng = _get_engine(request)
    items = eng.list_events(status=status, limit=limit)
    return {
        "enabled": eng.enabled,
        "unread_count": eng.unread_count(),
        "items": items,
    }


@router.post("/enabled")
async def set_enabled(payload: ProactiveToggleRequest, request: Request) -> dict[str, Any]:
    eng = _get_engine(request)
    return {"enabled": eng.set_enabled(payload.enabled)}


@router.post("/reminders")
async def create_reminder(payload: ReminderCreateRequest, request: Request) -> dict[str, Any]:
    eng = _get_engine(request)
    ev = eng.emit(
        category="reminder",
        title=payload.title,
        message=payload.message,
        reason="Promemoria creato dall'utente",
        severity=payload.severity,
        source="user_ui",
    )
    if ev is None:
        raise HTTPException(status_code=409, detail="Motore proattivo disabilitato.")
    return {"event": ev}


@router.patch("/events/{event_id}")
async def update_event(event_id: str, payload: StatusUpdateRequest, request: Request) -> dict[str, Any]:
    eng = _get_engine(request)
    updated = eng.mark_status(event_id, payload.status)
    if updated is None:
        raise HTTPException(status_code=404, detail="Notifica non trovata.")
    return {"event": updated}


@router.post("/events/read-all")
async def mark_all_read(request: Request) -> dict[str, Any]:
    eng = _get_engine(request)
    return {"updated": eng.mark_all_read()}


class TimerCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    seconds: int = Field(..., ge=1, le=604800)
    message: str = Field(default="", max_length=1000)


class DownloadWatchRequest(BaseModel):
    filename_hint: str = Field(..., min_length=1, max_length=160)
    title: str | None = Field(default=None, max_length=200)


@router.get("/scheduled")
async def list_scheduled(
    request: Request,
    status: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
) -> dict[str, Any]:
    eng = _get_engine(request)
    return {"items": eng.list_scheduled(status=status, kind=kind, limit=limit)}


@router.post("/timers")
async def create_timer(payload: TimerCreateRequest, request: Request) -> dict[str, Any]:
    eng = _get_engine(request)
    item = eng.schedule_timer(title=payload.title, seconds=payload.seconds, message=payload.message)
    return {"item": item}


@router.post("/watchers/downloads")
async def create_download_watch(payload: DownloadWatchRequest, request: Request) -> dict[str, Any]:
    eng = _get_engine(request)
    item = eng.watch_downloads(filename_hint=payload.filename_hint, title=payload.title)
    return {"item": item}


@router.delete("/scheduled/{item_id}")
async def cancel_scheduled(item_id: str, request: Request) -> dict[str, Any]:
    eng = _get_engine(request)
    cancelled = eng.cancel_scheduled(item_id)
    if cancelled is None:
        raise HTTPException(status_code=404, detail="Elemento pianificato non trovato.")
    return {"item": cancelled}


@router.post("/poll")
async def poll_scheduled(request: Request) -> dict[str, Any]:
    eng = _get_engine(request)
    browser = getattr(request.app.state, "browser_adapter", None)
    fired = eng.poll_due_items(browser_adapter=browser)
    return {"fired_count": len(fired), "fired": fired}
