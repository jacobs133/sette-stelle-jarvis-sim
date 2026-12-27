"""Endpoint REST autenticati di sola lettura per l'Audit Log append-only (JARVIS v0.4.0 F2)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from app.security.audit import AuditService

router = APIRouter(prefix="/audit", tags=["audit"])


def _get_audit(request: Request) -> AuditService:
    audit = getattr(request.app.state, "audit_service", None)
    if not isinstance(audit, AuditService):
        raise HTTPException(status_code=503, detail="Servizio Audit Log non inizializzato.")
    return audit


@router.get("/events")
async def list_audit_events(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    event_type: str | None = Query(default=None, max_length=120),
    severity: str | None = Query(default=None, max_length=32),
    outcome: str | None = Query(default=None, max_length=64),
    actor: str | None = Query(default=None, max_length=80),
    task_id: str | None = Query(default=None, max_length=120),
    search: str | None = Query(default=None, max_length=160),
) -> dict[str, Any]:
    """Restituisce le voci append-only dell'audit log con filtri sicuri."""
    audit = _get_audit(request)
    events = await asyncio.to_thread(
        audit.query,
        limit=limit,
        offset=offset,
        event_type=event_type,
        severity=severity,
        outcome=outcome,
        actor=actor,
        task_id=task_id,
        search=search,
    )
    return {
        "events": events,
        "count": len(events),
        "limit": limit,
        "offset": offset,
        "append_only": True,
    }


@router.get("/summary")
async def get_audit_summary(request: Request) -> dict[str, Any]:
    """Restituisce statistiche aggregate di sola lettura dell'audit log."""
    audit = _get_audit(request)
    return await asyncio.to_thread(audit.summary)
