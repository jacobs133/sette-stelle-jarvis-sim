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


def _probe_package_version(dist_name: str, import_name: str | None = None) -> tuple[bool, str | None]:
    """Verifica reale di installazione e versione di un pacchetto Python."""
    import importlib.metadata
    import importlib.util

    spec_name = import_name or dist_name.replace("-", "_")
    installed_spec = importlib.util.find_spec(spec_name) is not None
    try:
        ver = importlib.metadata.version(dist_name)
        return True, ver
    except importlib.metadata.PackageNotFoundError:
        return installed_spec, None
    except Exception:
        return installed_spec, None


@router.get("/full")
async def diagnostics_full_report(
    request: Request,
    frontend_version: str | None = Query(default=None, max_length=64),
) -> dict[str, Any]:
    """Diagnostica operativa completa a 5 livelli su tutti i 13 sottosistemi reali."""
    import platform
    import sys
    from datetime import datetime, timezone

    checked_at = datetime.now(timezone.utc).isoformat()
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
    ops_store = getattr(app_state, "ops_store", None)
    settings = getattr(app_state, "settings", None)

    is_windows = sys.platform == "win32"
    errors: dict[str, str] = {}

    # 1) Verifica reale versioni componenti e dipendenze mancanti
    pkg_specs: list[tuple[str, str, bool]] = [
        ("fastapi", "fastapi", True),
        ("uvicorn", "uvicorn", True),
        ("pydantic", "pydantic", True),
        ("pydantic-settings", "pydantic_settings", True),
        ("starlette", "starlette", True),
        ("httpx", "httpx", True),
        ("psutil", "psutil", True),
        ("mss", "mss", False),
        ("pillow", "PIL", False),
        ("pytesseract", "pytesseract", False),
        ("playwright", "playwright", False),
        ("faster-whisper", "faster_whisper", False),
        ("onnxruntime", "onnxruntime", False),
        ("piper-tts", "piper", False),
        ("openwakeword", "openwakeword", False),
    ]
    component_versions: dict[str, str | None] = {
        "python": platform.python_version(),
        "jarvis_backend": __version__,
    }
    missing_core: list[str] = []
    missing_optional: list[str] = []
    installed_flags: dict[str, bool] = {}
    for dist_name, mod_name, is_core in pkg_specs:
        present, ver = _probe_package_version(dist_name, mod_name)
        installed_flags[dist_name] = present
        component_versions[dist_name] = ver if present else None
        if not present:
            if is_core:
                missing_core.append(dist_name)
            else:
                missing_optional.append(dist_name)

    # 2) Controllo compatibilità versione frontend/backend
    clean_fe = (frontend_version or "").strip().lstrip("v") or None
    version_match: bool | None = (clean_fe == __version__) if clean_fe else None
    version_mismatch_detail: str | None = None
    if version_match is False:
        version_mismatch_detail = (
            f"Disallineamento versione: frontend v{clean_fe} vs backend v{__version__}. "
            "Riavvia o aggiorna entrambi i componenti."
        )
        errors["version"] = version_mismatch_detail

    # 3) Probe reale Ollama e modelli installati
    ollama_ok = False
    ollama_tested = False
    ollama_error: str | None = None
    ollama_endpoint = str(getattr(settings, "ollama_url", "") or getattr(provider, "_base_url", "") or "")
    installed_models: list[str] = []
    if provider is not None and hasattr(provider, "check_health"):
        ollama_tested = True
        try:
            ph = await provider.check_health()
            ollama_ok = bool(getattr(ph, "available", False))
            installed_models = list(getattr(ph, "installed_models", []) or [])
            if not ollama_ok:
                ollama_error = str(getattr(ph, "message", "") or "Ollama non raggiungibile.")
        except Exception as exc:
            ollama_ok = False
            ollama_error = f"{type(exc).__name__}: {exc}"
        if ollama_error:
            errors["ollama"] = ollama_error
    else:
        ollama_error = "Provider Ollama non inizializzato in app.state."
        errors["ollama"] = ollama_error

    # 4) Probe reale capacità native tool calling dei modelli installati
    tool_calling_models: list[str] = []
    tool_calling_tested = False
    if ollama_ok and provider is not None and hasattr(provider, "show_model"):
        tool_calling_tested = True
        for m in installed_models[:8]:
            try:
                caps = await provider.show_model(m)
                if getattr(caps, "supports_tools", False):
                    tool_calling_models.append(m)
            except Exception as exc:
                errors.setdefault("tool_calling", f"show_model({m}): {type(exc).__name__}: {exc}")

    # 5) Probe reale ToolRegistry
    tool_count = 0
    domains: dict[str, list[str]] = {}
    registry_tested = False
    registry_sample: list[str] = []
    if registry is not None and hasattr(registry, "names"):
        registry_tested = True
        try:
            names = list(registry.names())
            tool_count = len(names)
            registry_sample = names[:12]
            domains = registry.list_domains() if hasattr(registry, "list_domains") else {}
        except Exception as exc:
            errors["tool_registry"] = f"{type(exc).__name__}: {exc}"

    # 6) Probe reale Perception / Browser / Memory / Orchestrator
    perc_status: dict[str, Any] = {}
    if perception is not None and hasattr(perception, "status"):
        try:
            perc_status = dict(perception.status() or {})
        except Exception as exc:
            errors["computer_perception"] = f"{type(exc).__name__}: {exc}"

    browser_status: dict[str, Any] = {}
    if browser is not None and hasattr(browser, "status"):
        try:
            browser_status = dict(browser.status() or {})
        except Exception as exc:
            errors["browser"] = f"{type(exc).__name__}: {exc}"

    has_mss = installed_flags.get("mss", False)
    has_pil = installed_flags.get("pillow", False)
    has_tess = installed_flags.get("pytesseract", False)
    has_pw = installed_flags.get("playwright", False)
    vision_missing = [p for p, ok in (("mss", has_mss), ("pillow", has_pil), ("pytesseract", has_tess)) if not ok]
    browser_missing = [] if has_pw else ["playwright"]
    voice_missing = [
        p for p in ("faster-whisper", "onnxruntime", "piper-tts", "openwakeword")
        if not installed_flags.get(p, False)
    ]

    has_exp = getattr(memory, "experiences", None) is not None
    is_persistent_mem = memory is not None and memory.__class__.__name__ != "NoOpMemoryManager"

    active_tasks_count: int | None = None
    orch_tested = False
    if orchestrator is not None:
        orch_tested = True
        if ops_store is not None and hasattr(ops_store, "list_tasks"):
            try:
                tasks = ops_store.list_tasks(limit=100)
                active_tasks_count = sum(
                    1 for t in tasks if str(t.get("status") or "").lower() in {"pending", "running", "waiting_approval"}
                )
            except Exception as exc:
                errors["task_orchestrator"] = f"{type(exc).__name__}: {exc}"

    allowed_roots = list(getattr(getattr(perm_mgr, "path_guard", None), "allowed_roots", ()) or ())
    fs_loaded = registry is not None and (registry.get("fs.list") is not None or registry.get("fs.list_dir") is not None)
    fs_ok = bool(fs_loaded and allowed_roots)
    voice_loaded = voice is not None
    voice_status: dict[str, Any] = {}
    if voice_loaded and hasattr(voice, "health"):
        try:
            vh = await voice.health()
            voice_status = vh.model_dump() if hasattr(vh, "model_dump") else (vh if isinstance(vh, dict) else {})
        except Exception as exc:
            errors["voice_engine"] = f"{type(exc).__name__}: {exc}"

    subsystems: dict[str, dict[str, Any]] = {
        "ollama": {
            "implemented": True,
            "loaded": provider is not None,
            "available": ollama_ok,
            "tested": ollama_tested,
            "operationally_verified": ollama_ok,
            "error": ollama_error,
            "missing_deps": [],
            "details": {
                "endpoint": ollama_endpoint,
                "installed_models_count": len(installed_models),
                "models": installed_models[:20],
            },
        },
        "models": {
            "implemented": True,
            "loaded": router_svc is not None,
            "available": bool(installed_models),
            "tested": ollama_tested,
            "operationally_verified": bool(installed_models and router_svc is not None),
            "error": None if installed_models else ("Nessun modello locale rilevato." if ollama_ok else ollama_error),
            "missing_deps": [],
            "details": {"models": installed_models[:20], "tool_calling_models": tool_calling_models},
        },
        "tool_registry": {
            "implemented": True,
            "loaded": registry is not None,
            "available": tool_count > 0,
            "tested": registry_tested,
            "operationally_verified": tool_count > 0 and len(domains) >= 6,
            "error": errors.get("tool_registry"),
            "missing_deps": [],
            "details": {
                "total_tools": tool_count,
                "domains": {k: len(v) for k, v in domains.items()},
                "alphabetical_truncation": False,
                "sample_tools": registry_sample,
            },
        },
        "tool_calling": {
            "implemented": True,
            "loaded": provider is not None and hasattr(provider, "stream_events"),
            "available": ollama_ok,
            "tested": tool_calling_tested,
            "operationally_verified": bool(tool_calling_models),
            "error": errors.get("tool_calling"),
            "missing_deps": [],
            "details": {
                "native_models": tool_calling_models,
                "streaming_events_supported": hasattr(provider, "stream_events") if provider is not None else False,
                "discover_tool_enabled": True,
            },
        },
        "computer_perception": {
            "implemented": True,
            "loaded": perception is not None,
            "available": bool(has_mss and has_pil),
            "tested": bool(perception is not None and not errors.get("computer_perception")),
            "operationally_verified": bool(
                is_windows and has_mss and has_pil and perc_status.get("async_vision_localizer_configured")
            ),
            "error": errors.get("computer_perception"),
            "missing_deps": vision_missing,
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
            "tested": is_windows and bool(perc_status),
            "operationally_verified": bool(is_windows and perc_status.get("has_snapshot")),
            "error": None if is_windows else "UI Automation nativa disponibile solo su Windows 11.",
            "missing_deps": [],
            "details": {"native_windows_only": True, "platform": sys.platform},
        },
        "browser": {
            "implemented": True,
            "loaded": browser is not None,
            "available": bool(browser_status.get("available")) or has_pw,
            "tested": browser is not None and not errors.get("browser"),
            "operationally_verified": bool(browser_status.get("running") or browser_status.get("cdp_attached")),
            "error": errors.get("browser"),
            "missing_deps": browser_missing,
            "details": {"playwright_installed": has_pw, "status": browser_status},
        },
        "file_system": {
            "implemented": True,
            "loaded": fs_loaded,
            "available": fs_loaded,
            "tested": True,
            "operationally_verified": fs_ok,
            "error": None if fs_ok else "Tool filesystem o radici consentite PathGuard non configurati.",
            "missing_deps": [],
            "details": {"allowed_roots_count": len(allowed_roots)},
        },
        "task_orchestrator": {
            "implemented": True,
            "loaded": orchestrator is not None,
            "available": orchestrator is not None and hasattr(orchestrator, "begin_live_task"),
            "tested": orch_tested,
            "operationally_verified": orchestrator is not None and hasattr(orchestrator, "get_experience_guidance"),
            "error": errors.get("task_orchestrator"),
            "missing_deps": [],
            "details": {
                "live_lifecycle_wired": hasattr(orchestrator, "begin_live_task") if orchestrator is not None else False,
                "active_tasks_count": active_tasks_count,
                "experience_store_attached": has_exp,
            },
        },
        "memory": {
            "implemented": True,
            "loaded": memory is not None,
            "available": is_persistent_mem,
            "tested": memory is not None,
            "operationally_verified": is_persistent_mem and has_exp,
            "error": None if is_persistent_mem else "Memoria SQLite disattiva (NoOpMemoryManager).",
            "missing_deps": [],
            "details": {
                "backend_class": memory.__class__.__name__ if memory is not None else "None",
                "experience_store_attached": has_exp,
            },
        },
        "voice_engine": {
            "implemented": True,
            "loaded": voice_loaded,
            "available": voice_loaded and len(voice_missing) < 4,
            "tested": bool(voice_loaded and not errors.get("voice_engine")),
            "operationally_verified": False,
            "error": errors.get("voice_engine"),
            "missing_deps": voice_missing,
            "details": {
                "note": "Verifica microfono/TTS/Wake Word completa eseguibile solo su host Windows reale.",
                "health": voice_status,
            },
        },
        "permission_manager": {
            "implemented": True,
            "loaded": perm_mgr is not None,
            "available": perm_mgr is not None,
            "tested": perm_mgr is not None,
            "operationally_verified": perm_mgr is not None,
            "error": None if perm_mgr is not None else "PermissionManager non collegato.",
            "missing_deps": [],
            "details": {
                "internet_enabled": bool(getattr(perm_mgr, "internet_enabled", False)) if perm_mgr is not None else False
            },
        },
        "kill_switch": {
            "implemented": True,
            "loaded": ks is not None,
            "available": ks is not None,
            "tested": ks is not None,
            "operationally_verified": ks is not None,
            "error": None if ks is not None else "KillSwitch non collegato.",
            "missing_deps": [],
            "details": {"active": bool(getattr(ks, "is_active", False)) if ks is not None else False},
        },
    }

    return {
        "ok": True,
        "checked_at": checked_at,
        "timestamp": checked_at,
        "version": __version__,
        "backend_version": __version__,
        "frontend_version": clean_fe,
        "version_match": version_match,
        "version_mismatch_detail": version_mismatch_detail,
        "platform": sys.platform,
        "component_versions": component_versions,
        "missing_dependencies": {
            "core": missing_core,
            "optional": missing_optional,
        },
        "errors": errors,
        "ollama": {
            "available": ollama_ok,
            "endpoint": ollama_endpoint,
            "installed_models": installed_models,
            "tool_calling_models": tool_calling_models,
            "error": ollama_error,
        },
        "tool_registry": {
            "loaded": registry is not None,
            "total_tools": tool_count,
            "domains": {k: len(v) for k, v in domains.items()},
            "alphabetical_truncation": False,
        },
        "task_orchestrator": {
            "loaded": orchestrator is not None,
            "live_lifecycle_wired": hasattr(orchestrator, "begin_live_task") if orchestrator is not None else False,
            "active_tasks_count": active_tasks_count,
            "experience_store_attached": has_exp,
        },
        "subsystems": subsystems,
        "non_verified_reason_note": (
            "I controlli hardware Windows (UI Automation, mouse/tastiera, microfono, TTS, cattura schermo reale) "
            "sono segnalati come non verificati operativamente fuori da Windows 11."
        ),
    }
