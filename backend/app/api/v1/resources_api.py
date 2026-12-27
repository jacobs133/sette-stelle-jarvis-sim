"""Endpoint REST autenticati per il Resource Lease Manager & GpuLeaseCoordinator (JARVIS v0.4.0 F2)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from app.routing.leases import GpuLeaseCoordinator

router = APIRouter(prefix="/resources", tags=["resources"])


def _get_coordinator(request: Request) -> GpuLeaseCoordinator:
    coord = getattr(request.app.state, "gpu_lease_coordinator", None)
    if not isinstance(coord, GpuLeaseCoordinator):
        model_router = getattr(request.app.state, "model_router", None)
        if model_router is not None and isinstance(getattr(model_router, "leases", None), GpuLeaseCoordinator):
            return model_router.leases
        raise HTTPException(status_code=503, detail="Resource Lease Manager non inizializzato.")
    return coord


@router.get("/status")
async def get_resources_status(request: Request) -> dict[str, Any]:
    """Restituisce stato hardware reale, modelli Ollama in VRAM, lease attive, coda e priorità."""
    coord = _get_coordinator(request)
    return await asyncio.to_thread(coord.status_snapshot)


@router.get("/leases")
async def list_resource_leases(
    request: Request,
    include_history: bool = Query(default=True),
    limit: int = Query(default=40, ge=1, le=100),
) -> dict[str, Any]:
    """Elenca le lease GPU/CPU attive e lo storico recente."""
    coord = _get_coordinator(request)
    return await asyncio.to_thread(coord.list_leases, include_history=include_history, limit=limit)


@router.post("/leases/{lease_id}/release")
async def force_release_lease(lease_id: str, request: Request) -> dict[str, Any]:
    """Rilascia manualmente una lease attiva (utile in caso di attività bloccata)."""
    coord = _get_coordinator(request)
    released = coord.release(lease_id, reason="manual_ui_release")
    if not released:
        raise HTTPException(status_code=404, detail="Lease non trovata o già rilasciata.")
    return {"released": True, "lease_id": lease_id}


@router.get("/routing-history")
async def get_routing_history(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """Restituisce lo storico tecnico persistito del Model Router da operations.db."""
    ops_store = getattr(request.app.state, "ops_store", None)
    list_fn = getattr(ops_store, "list_routing_history", None)
    if not callable(list_fn) or not getattr(ops_store, "enabled", False):
        return {"entries": [], "total": 0, "persisted": False}
    entries = await asyncio.to_thread(list_fn, limit=limit)
    return {"entries": entries, "total": len(entries), "persisted": True}
