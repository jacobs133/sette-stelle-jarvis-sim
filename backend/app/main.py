"""Entry point FastAPI per il backend locale di JARVIS."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import __version__
from app.api.v1.router import api_v1_router
from app.config import Settings, get_settings
from app.errors import JarvisError
from app.logging_config import configure_logging
from app.memory.base import MemoryManager, NoOpMemoryManager
from app.memory.sqlite_manager import SQLiteMemoryManager
from app.providers.base import ModelProvider
from app.providers.registry import create_model_provider
from app.routing.base import RouterConfig
from app.routing.discovery import OllamaModelDiscovery
from app.routing.hardware import LocalHardwareMonitor
from app.routing.service import ModelRouterService, load_persisted_router_config
from app.services.chat import ChatService
from app.settings_store import AppSettingsStore
from app.voice.registry import VoiceRegistry, build_default_voice_registry
from app.voice.service import VoiceService, apply_persisted_voice_config

logger = logging.getLogger("jarvis.http")


def create_app(
    *,
    settings: Settings | None = None,
    provider: ModelProvider | None = None,
    memory_manager: MemoryManager | None = None,
    model_router: ModelRouterService | None = None,
    voice_registry: VoiceRegistry | None = None,
    voice_service: VoiceService | None = None,
) -> FastAPI:
    """Factory dell'app FastAPI, utile sia in produzione locale sia nei test."""
    active_settings = settings if settings is not None else apply_persisted_voice_config(get_settings())
    configure_logging(active_settings.log_level)

    active_provider = provider or create_model_provider(active_settings)
    if memory_manager is not None:
        active_memory: MemoryManager = memory_manager
    elif active_settings.memory_enabled and active_settings.resolve_data_dir() is not None:
        data_dir = active_settings.ensure_data_dirs()
        assert data_dir is not None
        active_memory = SQLiteMemoryManager(
            data_dir=data_dir,
            ollama_url=active_settings.ollama_url,
            embedding_model=active_settings.memory_embedding_model or None,
        )
    else:
        active_memory = NoOpMemoryManager()
        logger.warning(
            "Memoria personale persistente disattiva (NoOpMemoryManager): imposta JARVIS_DATA_DIR per abilitare SQLite.",
            extra={"event": "memory_disabled_fallback"},
        )

    if model_router is not None:
        active_router = model_router
    else:
        router_config_path = active_settings.resolve_router_config_path()
        if router_config_path is not None and router_config_path.is_file():
            initial_router_cfg = load_persisted_router_config(router_config_path)
        else:
            initial_router_cfg = RouterConfig(
                enabled=active_settings.router_enabled,
                mode=active_settings.router_default_mode,
            )
        active_router = ModelRouterService(
            discovery=OllamaModelDiscovery(
                base_url=active_settings.ollama_url,
                timeout_seconds=active_settings.ollama_health_timeout_seconds,
                cache_ttl_seconds=active_settings.router_discovery_ttl_seconds,
            ),
            default_model=active_settings.ollama_model,
            hardware_monitor=LocalHardwareMonitor(
                cache_ttl_seconds=active_settings.router_hardware_ttl_seconds
            ),
            config_path=router_config_path,
            initial_config=initial_router_cfg,
        )

    chat_service = ChatService(
        provider=active_provider,
        settings=active_settings,
        memory_manager=active_memory,
        model_router=active_router,
    )
    active_voice_registry = voice_registry or build_default_voice_registry()
    active_voice_service = voice_service or VoiceService(
        settings=active_settings,
        registry=active_voice_registry,
    )
    app_settings_store = AppSettingsStore(active_settings.resolve_app_settings_path())

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        retry_task: asyncio.Task[object] | None = None
        if isinstance(active_memory, SQLiteMemoryManager):
            async def _startup_retry() -> None:
                try:
                    await asyncio.to_thread(active_memory.retry_pending_extractions, limit=50)
                except Exception:
                    logger.warning(
                        "Retry automatico delle estrazioni pendenti non riuscito",
                        extra={"event": "memory_startup_retry_error"},
                    )

            retry_task = asyncio.create_task(_startup_retry())
        try:
            yield
        finally:
            if retry_task is not None and not retry_task.done():
                retry_task.cancel()
            await active_voice_service.aclose()
            if isinstance(active_memory, SQLiteMemoryManager):
                active_memory.close()

    app = FastAPI(
        title=active_settings.app_name,
        version=__version__,
        description="Backend locale e indipendente per JARVIS (Chat + Voce V3 + Memoria Personale V4).",
        lifespan=lifespan,
    )

    app.state.settings = active_settings
    app.state.app_settings_store = app_settings_store
    app.state.provider = active_provider
    app.state.memory_manager = active_memory
    app.state.model_router = active_router
    app.state.chat_service = chat_service
    app.state.voice_registry = active_voice_registry
    app.state.voice_service = active_voice_service

    app.add_middleware(
        CORSMiddleware,
        allow_origins=active_settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Accept", "X-Request-Id", "X-Jarvis-Turn-Id"],
        expose_headers=[
            "X-Request-Id",
            "X-Jarvis-Conversation-Id",
            "X-Jarvis-Message-Id",
            "X-Jarvis-Provider",
            "X-Jarvis-Model",
            "X-Jarvis-Streamed",
            "X-Jarvis-Memory-Count",
            "X-Jarvis-Context-Mode",
            "X-Jarvis-Chunks-Total",
            "X-Jarvis-Chunks-Sent",
            "X-Jarvis-Message-Saved",
            "X-Jarvis-Voice",
            "X-Jarvis-Turn-Id",
            "X-Jarvis-Router-Mode",
            "X-Jarvis-Router-Task",
            "X-Jarvis-Router-Task-Label",
            "X-Jarvis-Router-Reason",
            "X-Jarvis-Router-Fallback",
            "X-Jarvis-Router-Time-Ms",
        ],
    )

    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next):
        request_id = str(uuid.uuid4())
        request.state.request_id = request_id
        started = time.perf_counter()
        response = await call_next(request)
        duration_ms = int((time.perf_counter() - started) * 1000)

        response.headers["X-Request-Id"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"

        logger.info(
            "Richiesta HTTP completata",
            extra={
                "event": "http_request",
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        return response

    @app.exception_handler(JarvisError)
    async def handle_jarvis_error(request: Request, exc: JarvisError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        logger.warning(
            "Errore applicativo gestito",
            extra={
                "event": "jarvis_error",
                "request_id": request_id,
                "path": request.url.path,
                "status_code": exc.status_code,
                "error_code": exc.code,
            },
        )
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.message, "code": exc.code, "request_id": request_id},
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        # Non restituire o loggare i valori raw inviati (potrebbero contenere testo dell'utente).
        fields = [
            ".".join(str(part) for part in err.get("loc", []) if part != "body")
            for err in exc.errors()
        ]
        logger.warning(
            "Validazione richiesta fallita",
            extra={
                "event": "validation_error",
                "request_id": request_id,
                "path": request.url.path,
                "status_code": 422,
                "error_code": "validation_error",
            },
        )
        detail = f"Campi non validi: {', '.join(f for f in fields if f)}." if any(fields) else "Richiesta non valida."
        return JSONResponse(
            status_code=422,
            content={"error": detail, "code": "validation_error", "request_id": request_id},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        logger.error(
            "Errore interno imprevisto",
            extra={
                "event": "internal_error",
                "request_id": request_id,
                "path": request.url.path,
                "status_code": 500,
                "error_code": "internal_error",
            },
            exc_info=exc,
        )
        return JSONResponse(
            status_code=500,
            content={
                "error": "Errore interno del backend locale.",
                "code": "internal_error",
                "request_id": request_id,
            },
        )

    app.include_router(api_v1_router)
    return app


app = create_app()
