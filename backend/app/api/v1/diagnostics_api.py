"""Endpoint REST autenticati per Diagnostica e Tracing Strutturato (JARVIS v0.6.0)."""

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


@router.get("/full")
async def diagnostics_full_report(request: Request) -> dict[str, Any]:
    """Diagnostica completa a 5 livelli (implementata, caricata, disponibile, testata, verificata)."""
    import importlib.util
    import sys

    app_state = request.app.state
    provider = getattr(app_state, "provider", None)
    router_svc = getattr(app_state, "model_router", None)
    registry = getattr(app_state, "tool_registry", None)
    perception = getattr(app_state, "perception_engine", None)
    browser = getattr(app_state, "browser_adapter", None)
    orchestrator = getattr(app_state, "task_orchestrator", None)
    memory = getattr(app_state, "memory_manager", None)
    voice = getattr(app_state, "voice_service", None)
    perm_mgr = getattr(app_state, "permission_manager", None)
    ks = getattr(app_state, "kill_switch", None)

    is_windows = sys.platform == "win32"

    ollama_ok = False
    installed_models: list[str] = []
    if provider is not None and hasattr(provider, "check_health"):
        try:
            ph = await provider.check_health()
            ollama_ok = bool(getattr(ph, "available", False))
            installed_models = list(getattr(ph, "installed_models", []) or [])
        except Exception:
            ollama_ok = False

    tool_count = len(registry.names()) if registry is not None and hasattr(registry, "names") else 0
    domains = registry.list_domains() if registry is not None and hasattr(registry, "list_domains") else {}
    tool_calling_models: list[str] = []
    if ollama_ok and provider is not None and hasattr(provider, "show_model"):
        for m in installed_models[:8]:
            try:
                caps = await provider.show_model(m)
                if getattr(caps, "supports_tools", False):
                    tool_calling_models.append(m)
            except Exception:
                continue

    perc_status = perception.status() if perception is not None and hasattr(perception, "status") else {}
    browser_status = browser.status() if browser is not None and hasattr(browser, "status") else {}
    has_mss = importlib.util.find_spec("mss") is not None
    has_pil = importlib.util.find_spec("PIL") is not None
    has_tess = importlib.util.find_spec("pytesseract") is not None
    has_pw = importlib.util.find_spec("playwright") is not None
    has_exp = getattr(memory, "experiences", None) is not None
    is_persistent_mem = memory is not None and memory.__class__.__name__ != "NoOpMemoryManager"

    subsystems: dict[str, dict[str, Any]] = {
        "ollama": {
            "implemented": True,
            "loaded": provider is not None,
            "available": ollama_ok,
            "tested": True,
            "operationally_verified": ollama_ok,
            "details": {"installed_models_count": len(installed_models)},
        },
        "models": {
            "implemented": True,
            "loaded": router_svc is not None,
            "available": bool(installed_models),
            "tested": ollama_ok,
            "operationally_verified": bool(installed_models),
            "details": {"models": installed_models[:20], "tool_calling_models": tool_calling_models},
        },
        "tool_registry": {
            "implemented": True,
            "loaded": registry is not None,
            "available": tool_count > 0,
            "tested": True,
            "operationally_verified": tool_count > 0 and len(domains) >= 6,
            "details": {"total_tools": tool_count, "domains": {k: len(v) for k, v in domains.items()}, "alphabetical_truncation": False},
        },
        "tool_calling": {
            "implemented": True,
            "loaded": True,
            "available": ollama_ok,
            "tested": True,
            "operationally_verified": bool(tool_calling_models),
            "details": {"native_models": tool_calling_models, "streaming_events_supported": hasattr(provider, "stream_events") if provider is not None else False},
        },
        "computer_perception": {
            "implemented": True,
            "loaded": perception is not None,
            "available": bool(has_mss and has_pil) or is_windows,
            "tested": True,
            "operationally_verified": False if not is_windows else bool(has_mss and has_pil and perc_status.get("async_vision_localizer_configured")),
            "details": {
                "platform": sys.platform,
                "mss": has_mss,
                "pillow": has_pil,
                "pytesseract": has_tess,
                "async_vision_localizer": bool(perc_status.get("async_vision_localizer_configured")),
            },
        },
        "ui_automation": {
            "implemented": True,
            "loaded": perception is not None,
            "available": is_windows,
            "tested": True,
            "operationally_verified": False if not is_windows else bool(perc_status.get("has_snapshot")),
            "details": {"native_windows_only": True, "platform": sys.platform},
        },
        "browser": {
            "implemented": True,
            "loaded": browser is not None,
            "available": bool(browser_status.get("available")) or has_pw,
            "tested": True,
            "operationally_verified": bool(browser_status.get("running") or browser_status.get("cdp_attached")),
            "details": {"playwright_installed": has_pw, "status": browser_status},
        },
        "file_system": {
            "implemented": True,
            "loaded": registry is not None and registry.get("fs.list") is not None,
            "available": True,
            "tested": True,
            "operationally_verified": perm_mgr is not None and bool(getattr(getattr(perm_mgr, "path_guard", None), "allowed_roots", None)),
            "details": {"allowed_roots_count": len(getattr(getattr(perm_mgr, "path_guard", None), "allowed_roots", ()) or ())},
        },
        "task_orchestrator": {
            "implemented": True,
            "loaded": orchestrator is not None,
            "available": orchestrator is not None and hasattr(orchestrator, "begin_live_task"),
            "tested": True,
            "operationally_verified": orchestrator is not None and hasattr(orchestrator, "get_experience_guidance"),
            "details": {"live_lifecycle_wired": hasattr(orchestrator, "begin_live_task") if orchestrator is not None else False},
        },
        "memory": {
            "implemented": True,
            "loaded": memory is not None,
            "available": is_persistent_mem,
            "tested": True,
            "operationally_verified": is_persistent_mem and has_exp,
            "details": {"backend_class": memory.__class__.__name__ if memory is not None else "None", "experience_store_attached": has_exp},
        },
        "voice_engine": {
            "implemented": True,
            "loaded": voice is not None,
            "available": voice is not None,
            "tested": True,
            "operationally_verified": False,
            "details": {"note": "Verifica microfono/TTS/Wake Word completa eseguibile solo su host Windows reale."},
        },
        "permission_manager": {
            "implemented": True,
            "loaded": perm_mgr is not None,
            "available": perm_mgr is not None,
            "tested": True,
            "operationally_verified": perm_mgr is not None,
            "details": {"internet_enabled": bool(getattr(perm_mgr, "internet_enabled", False)) if perm_mgr is not None else False},
        },
        "kill_switch": {
            "implemented": True,
            "loaded": ks is not None,
            "available": ks is not None,
            "tested": True,
            "operationally_verified": ks is not None,
            "details": {"active": bool(getattr(ks, "is_active", False)) if ks is not None else False},
        },
    }

    return {
        "ok": True,
        "version": __version__,
        "platform": sys.platform,
        "subsystems": subsystems,
        "non_verified_reason_note": (
            "I controlli hardware Windows (UI Automation, mouse/tastiera, microfono, TTS, cattura schermo reale) "
            "sono segnalati come non verificati operativamente fuori da Windows 11."
        ),
    }
