"""Endpoint REST per l'Intelligent Model Router di JARVIS (/api/v1/router/*)."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.routing.base import (
    DiscoverySnapshot,
    HardwareSnapshot,
    ModelCandidateScore,
    ModelProfile,
    RoutingDecision,
    RoutingLogEntry,
    TASK_CATEGORY_LABELS,
    TaskClassification,
)
from app.routing.schemas import (
    HardwareSnapshotSchema,
    ModelCandidateScoreSchema,
    ModelProfileSchema,
    RouterClearLogsResponse,
    RouterConfigSchema,
    RouterConfigUpdateRequest,
    RouterLogsResponse,
    RouterModelsResponse,
    RouterPreviewRequest,
    RouterStatusResponse,
    RoutingDecisionSchema,
    RoutingLogEntrySchema,
    TaskClassificationSchema,
)
from app.routing.service import ModelRouterService

router = APIRouter(prefix="/router", tags=["router"])


def _get_router_service(request: Request) -> ModelRouterService:
    return request.app.state.model_router


def _hardware_to_schema(hw: HardwareSnapshot) -> HardwareSnapshotSchema:
    return HardwareSnapshotSchema(
        ram_total_gb=hw.ram_total_gb,
        ram_used_gb=hw.ram_used_gb,
        ram_available_gb=hw.ram_available_gb,
        cpu_percent=hw.cpu_percent,
        gpu_name=hw.gpu_name,
        gpu_vendor=hw.gpu_vendor,
        gpu_percent=hw.gpu_percent,
        vram_total_gb=hw.vram_total_gb,
        vram_used_gb=hw.vram_used_gb,
        vram_available_gb=hw.vram_available_gb,
        detection_source=hw.detection_source,
        notes=list(hw.notes),
        captured_at=hw.captured_at,
    )


def _model_to_schema(model: ModelProfile) -> ModelProfileSchema:
    return ModelProfileSchema(
        name=model.name,
        provider=model.provider,
        model_id=model.model_id,
        family=model.family,
        size_bytes=model.size_bytes,
        parameter_billions=model.parameter_billions,
        quantization=model.quantization,
        estimated_vram_gb=model.estimated_vram_gb,
        context_length=model.context_length,
        loaded_in_vram=model.loaded_in_vram,
        available=model.available,
        capabilities=list(model.capabilities),
        quality_tier=model.quality_tier,
        speed_tier=model.speed_tier,
        reasoning_tier=model.reasoning_tier,
        coding_tier=model.coding_tier,
        multimodal=model.multimodal,
        supports_tools=model.supports_tools,
        unavailable_reason=model.unavailable_reason,
    )


def _candidate_to_schema(cand: ModelCandidateScore) -> ModelCandidateScoreSchema:
    return ModelCandidateScoreSchema(
        model=cand.model,
        total_score=cand.total_score,
        task_fit=cand.task_fit,
        quality_score=cand.quality_score,
        reasoning_score=cand.reasoning_score,
        context_fit=cand.context_fit,
        hardware_fit=cand.hardware_fit,
        latency_score=cand.latency_score,
        stickiness_bonus=cand.stickiness_bonus,
        loaded_in_vram=cand.loaded_in_vram,
        estimated_vram_gb=cand.estimated_vram_gb,
        fits_vram=cand.fits_vram,
        fits_ram=cand.fits_ram,
        disqualified=cand.disqualified,
        note=cand.note,
    )


def _classification_to_schema(task: TaskClassification) -> TaskClassificationSchema:
    return TaskClassificationSchema(
        category=task.category,
        category_label=TASK_CATEGORY_LABELS.get(task.category, task.category),
        complexity=task.complexity,
        requires_reasoning=task.requires_reasoning,
        requires_code=task.requires_code,
        context_chars=task.context_chars,
        input_mode=task.input_mode,
        memory_items_count=task.memory_items_count,
        confidence=task.confidence,
        signals=list(task.signals),
    )


def _decision_to_schema(decision: RoutingDecision) -> RoutingDecisionSchema:
    return RoutingDecisionSchema(
        selected_model=decision.selected_model,
        provider=decision.provider,
        mode=decision.mode,
        classification=_classification_to_schema(decision.classification),
        reason=decision.reason,
        selection_time_ms=decision.selection_time_ms,
        fallback_models=list(decision.fallback_models),
        candidates=[_candidate_to_schema(c) for c in decision.candidates],
        fallback_used=decision.fallback_used,
        fallback_reason=decision.fallback_reason,
        manual_model_unavailable=decision.manual_model_unavailable,
        decided_at=decision.decided_at,
    )


def _config_to_schema(service: ModelRouterService) -> RouterConfigSchema:
    cfg = service.config
    return RouterConfigSchema(
        enabled=cfg.enabled,
        mode=cfg.mode,
        manual_model=cfg.manual_model,
        speed_quality_bias=cfg.speed_quality_bias,
        keep_loaded_preference=cfg.keep_loaded_preference,
        stickiness_margin=cfg.stickiness_margin,
        allow_manual_fallback=cfg.allow_manual_fallback,
        voice_prefer_speed=cfg.voice_prefer_speed,
        persisted=service.config_persisted,
    )


def _log_to_schema(entry: RoutingLogEntry) -> RoutingLogEntrySchema:
    return RoutingLogEntrySchema(
        id=entry.id,
        timestamp=entry.timestamp,
        task_category=entry.task_category,
        task_category_label=TASK_CATEGORY_LABELS.get(entry.task_category, entry.task_category),
        complexity=entry.complexity,
        input_mode=entry.input_mode,
        mode=entry.mode,
        selected_model=entry.selected_model,
        provider=entry.provider,
        alternatives=list(entry.alternatives),
        reason=entry.reason,
        selection_time_ms=entry.selection_time_ms,
        fallback_used=entry.fallback_used,
        fallback_reason=entry.fallback_reason,
        vram_available_gb=entry.vram_available_gb,
        ram_available_gb=entry.ram_available_gb,
        gpu_percent=entry.gpu_percent,
        cpu_percent=entry.cpu_percent,
        memory_items_count=entry.memory_items_count,
    )


def _build_status_response(
    service: ModelRouterService,
    discovery: DiscoverySnapshot,
    hardware: HardwareSnapshot,
) -> RouterStatusResponse:
    last = service.last_decision
    return RouterStatusResponse(
        config=_config_to_schema(service),
        ollama_available=discovery.ollama_available,
        discovery_error=discovery.error,
        models=[_model_to_schema(m) for m in discovery.models],
        hardware=_hardware_to_schema(hardware),
        last_decision=_decision_to_schema(last) if last is not None else None,
        last_used_model=service.last_used_model,
        checked_at=discovery.checked_at,
    )


@router.get("/status", response_model=RouterStatusResponse)
async def get_router_status(request: Request) -> RouterStatusResponse:
    """Restituisce configurazione attiva, modelli rilevati, hardware e ultima decisione."""
    service = _get_router_service(request)
    discovery = await service.discover(force_refresh=False)
    hardware = await service.hardware_snapshot(force_refresh=False)
    return _build_status_response(service, discovery, hardware)


@router.get("/config", response_model=RouterConfigSchema)
async def get_router_config(request: Request) -> RouterConfigSchema:
    """Legge la configurazione persistente corrente del Model Router."""
    return _config_to_schema(_get_router_service(request))


@router.post("/config", response_model=RouterConfigSchema)
async def update_router_config(
    payload: RouterConfigUpdateRequest,
    request: Request,
) -> RouterConfigSchema:
    """Aggiorna e persiste la configurazione locale del Model Router."""
    service = _get_router_service(request)
    clear_manual = payload.manual_model is not None and payload.manual_model.strip() == ""
    service.update_config(
        enabled=payload.enabled,
        mode=payload.mode,
        manual_model=payload.manual_model if not clear_manual else None,
        clear_manual_model=clear_manual,
        speed_quality_bias=payload.speed_quality_bias,
        keep_loaded_preference=payload.keep_loaded_preference,
        stickiness_margin=payload.stickiness_margin,
        allow_manual_fallback=payload.allow_manual_fallback,
        voice_prefer_speed=payload.voice_prefer_speed,
    )
    return _config_to_schema(service)


@router.get("/models", response_model=RouterModelsResponse)
async def get_router_models(request: Request) -> RouterModelsResponse:
    """Elenca i modelli rilevati dinamicamente sul runtime locale."""
    service = _get_router_service(request)
    discovery = await service.discover(force_refresh=False)
    return RouterModelsResponse(
        ollama_available=discovery.ollama_available,
        error=discovery.error,
        models=[_model_to_schema(m) for m in discovery.models],
        checked_at=discovery.checked_at,
    )


@router.post("/refresh", response_model=RouterStatusResponse)
async def refresh_router_state(request: Request) -> RouterStatusResponse:
    """Forza il refresh immediato della discovery Ollama e delle metriche hardware."""
    service = _get_router_service(request)
    discovery = await service.discover(force_refresh=True)
    hardware = await service.hardware_snapshot(force_refresh=True)
    return _build_status_response(service, discovery, hardware)


@router.post("/preview", response_model=RoutingDecisionSchema)
async def preview_router_decision(
    payload: RouterPreviewRequest,
    request: Request,
) -> RoutingDecisionSchema:
    """Simula la scelta del modello senza invocare Ollama né salvare log."""
    service = _get_router_service(request)
    decision = await service.route_request(
        message=payload.message,
        history_chars=payload.history_chars,
        memory_items_count=payload.memory_items_count,
        is_memory_recall_query=payload.is_memory_recall_query,
        input_mode=payload.input_mode,
        record_log=False,
    )
    return _decision_to_schema(decision)


@router.get("/logs", response_model=RouterLogsResponse)
async def get_router_logs(
    request: Request,
    limit: int = Query(default=40, ge=1, le=100),
) -> RouterLogsResponse:
    """Restituisce i log tecnici recenti (senza testo prompt, memorie o credenziali)."""
    service = _get_router_service(request)
    entries = service.get_logs(limit=limit)
    return RouterLogsResponse(
        entries=[_log_to_schema(item) for item in entries],
        total=len(entries),
    )


@router.delete("/logs", response_model=RouterClearLogsResponse)
async def clear_router_logs(request: Request) -> RouterClearLogsResponse:
    """Svuota il buffer in memoria dei log decisionali del router."""
    service = _get_router_service(request)
    service.clear_logs()
    return RouterClearLogsResponse()
