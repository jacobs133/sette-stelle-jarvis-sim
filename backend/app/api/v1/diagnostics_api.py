"""Endpoint REST autenticati per Diagnostica e Tracing Strutturato (JARVIS v0.5.3)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from app import __version__
from app.observability.tracing import TraceStore, get_trace_store

router = APIRouter(prefix="/diagnostics", tags=["diagnostics"])


def _store(request: Request) -> TraceStore:
    st = getattr(request.app.state, "trace_store", None)
    if isinstance(st, TraceStore):
        return st
    return get_trace_store()


@router.get("/traces")
async def list_traces(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    task_id: str | None = Query(default=None, max_length=128),
    status: str | None = Query(default=None, max_length=64),
    has_error: bool | None = Query(default=None),
) -> dict[str, Any]:
    store = _store(request)
    items = store.list_traces(
        limit=limit,
        task_id=task_id,
        status=status,
        has_error=has_error,
    )
    return {
        "ok": True,
        "count": len(items),
        "traces": items,
        "stats": store.summary_stats(),
    }


@router.get("/traces/{request_id}")
async def get_trace_detail(request_id: str, request: Request) -> dict[str, Any]:
    store = _store(request)
    trace = store.get_trace(request_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="Traccia non trovata.")
    return {"ok": True, "trace": trace}


@router.delete("/traces")
async def clear_traces(request: Request) -> dict[str, Any]:
    store = _store(request)
    removed = store.clear()
    audit = getattr(request.app.state, "audit_service", None)
    if audit is not None:
        try:
            audit.record(
                event_type="diagnostics.traces_cleared",
                outcome="cleared",
                actor="user_ui",
                target_summary="diagnostics.traces",
                metadata={"removed": removed},
            )
        except Exception:
            pass
    return {"ok": True, "removed": removed}


@router.get("/health-summary")
async def diagnostics_health_summary(request: Request) -> dict[str, Any]:
    store = _store(request)
    perception = getattr(request.app.state, "perception_engine", None)
    browser = getattr(request.app.state, "browser_adapter", None)
    orchestrator = getattr(request.app.state, "task_orchestrator", None)
    perm_mgr = getattr(request.app.state, "permission_manager", None)
    router_svc = getattr(request.app.state, "model_router", None)

    browser_status = browser.status() if browser is not None and hasattr(browser, "status") else None
    perception_status = perception.status() if perception is not None and hasattr(perception, "status") else None
    last_decision = getattr(router_svc, "last_decision", None) if router_svc is not None else None

    return {
        "ok": True,
        "version": __version__,
        "tracing": store.summary_stats(),
        "perception": perception_status,
        "browser": browser_status,
        "internet_enabled": bool(getattr(perm_mgr, "internet_enabled", False)) if perm_mgr is not None else False,
        "orchestrator_attached": orchestrator is not None,
        "last_model_decision": (
            {
                "selected_model": last_decision.selected_model,
                "mode": last_decision.mode,
                "category": last_decision.classification.category,
                "reason": last_decision.reason,
                "fallback_used": last_decision.fallback_used,
            }
            if last_decision is not None
            else None
        ),
    }
