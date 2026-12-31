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
from app.events.bus import EventBus
from app.logging_config import configure_logging
from app.memory.base import MemoryManager, NoOpMemoryManager
from app.memory.sqlite_manager import SQLiteMemoryManager
from app.ops_store.repository import NoOpOperationsStore, OperationsStore
from app.providers.base import ModelProvider
from app.providers.registry import create_model_provider
from app.routing.base import RouterConfig
from app.routing.discovery import OllamaModelDiscovery
from app.routing.hardware import LocalHardwareMonitor
from app.routing.leases import GpuLeaseCoordinator, LeaseConfig
from app.routing.service import ModelRouterService, load_persisted_router_config
from app.security.audit import AuditService
from app.security.auth import SessionAuthConfig, SessionAuthManager, SessionAuthMiddleware
from app.security.path_guard import PathGuard, default_protected_paths
from app.security.permissions import PermissionManager
from app.agents.orchestrator import TaskOrchestrator
from app.proactive.engine import ProactiveEngine
from app.services.chat import ChatService
from app.services.chat_actions import ChatActionBridge
from app.settings_store import AppSettingsStore
from app.tools.app_adapters import build_default_app_adapter_registry
from app.tools.app_launcher import WindowsAppLauncher
from app.tools.browser_tools import build_browser_tools
from app.tools.computer_autonomy import build_computer_autonomy_tools
from app.tools.computer_perception import ComputerPerceptionEngine
from app.tools.dev_tools import build_dev_tools
from app.tools.engine import ToolExecutionEngine
from app.tools.fs_tools import build_fs_tools
from app.tools.lifecycle import KillSwitchController
from app.tools.memory_tools import build_memory_tools
from app.tools.powershell_tool import PowerShellTool
from app.tools.registry import ToolRegistry
from app.tools.system_tools import build_system_tools
from app.tools.ui_automation_tool import WindowsUiAutomationTool
from app.voice.providers.turn_manager import VoiceTurnManager
from app.voice.providers.wakeword import LocalWakeWordEngine
from app.voice.registry import VoiceRegistry, build_default_voice_registry
from app.voice.service import VoiceService, apply_persisted_voice_config, resolve_startup_voice_settings
from app.observability.tracing import TraceStore, set_trace_store
from app.tools.screen_capture import OllamaVisionService
from app.web.browser_adapter import IsolatedBrowserAdapter
from app.web.fetch_client import SafeWebFetchClient
from app.web.policy import WebPolicy
from app.web.search_provider import SearXNGSearchProvider

logger = logging.getLogger("jarvis.http")


def create_app(
    *,
    settings: Settings | None = None,
    provider: ModelProvider | None = None,
    memory_manager: MemoryManager | None = None,
    model_router: ModelRouterService | None = None,
    voice_registry: VoiceRegistry | None = None,
    voice_service: VoiceService | None = None,
    event_bus: EventBus | None = None,
    ops_store: OperationsStore | NoOpOperationsStore | None = None,
    auth_manager: SessionAuthManager | None = None,
) -> FastAPI:
    """Factory dell'app FastAPI, utile sia in produzione locale sia nei test."""
    active_settings = settings if settings is not None else apply_persisted_voice_config(get_settings())
    configure_logging(active_settings.log_level)

    active_auth = auth_manager or SessionAuthManager(
        SessionAuthConfig(
            auth_mode=active_settings.auth_mode,
            runtime_mode=active_settings.runtime_mode,
            configured_token=active_settings.session_token,
            instance_id=active_settings.instance_id,
        )
    )
    active_event_bus = event_bus or EventBus()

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

    app_settings_store = AppSettingsStore(active_settings.resolve_app_settings_path())
    consolidated_values = app_settings_store.load()
    if settings is None:
        active_settings = resolve_startup_voice_settings(
            active_settings,
            consolidated_values,
            app_settings_path=app_settings_store.path,
        )
    res_cfg = consolidated_values.get("resources") if isinstance(consolidated_values.get("resources"), dict) else {}
    sec_cfg = consolidated_values.get("security") if isinstance(consolidated_values.get("security"), dict) else {}

    if ops_store is not None:
        active_ops_store: OperationsStore | NoOpOperationsStore = ops_store
    elif active_settings.resolve_data_dir() is not None:
        data_dir = active_settings.ensure_data_dirs()
        assert data_dir is not None
        active_ops_store = OperationsStore(data_dir=data_dir)
    else:
        active_ops_store = NoOpOperationsStore()

    active_audit = AuditService(ops_store=active_ops_store, event_bus=active_event_bus)
    if app_settings_store.last_migration_backups:
        active_audit.record(
            event_type="settings.migrated",
            outcome="migrated",
            actor="backend",
            severity="info",
            target_summary="settings/app_settings.json",
            metadata={
                "schema_version": consolidated_values.get("schema_version"),
                "migrated_from": list(consolidated_values.get("migrated_from") or []),
                "backup_count": len(app_settings_store.last_migration_backups),
            },
            publish_event=False,
        )

    from app.tools.windows_paths import default_user_allowed_roots

    configured_roots = list(sec_cfg.get("allowed_roots") or [])
    effective_roots = configured_roots if configured_roots else default_user_allowed_roots()
    active_path_guard = PathGuard(
        allowed_roots=effective_roots,
        denied_paths=default_protected_paths(active_settings.resolve_data_dir()),
    )
    active_permission_manager = PermissionManager(
        ops_store=active_ops_store,
        audit=active_audit,
        path_guard=active_path_guard,
        event_bus=active_event_bus,
        internet_enabled=bool(sec_cfg.get("internet_enabled", False)),
        approval_ttl_seconds=int(sec_cfg.get("approval_ttl_seconds", 300)),
        default_confirmations=bool(consolidated_values.get("confirmations", True)),
        autonomy_mode=str(consolidated_values.get("autonomy_mode", "balanced")),
    )

    if model_router is not None:
        active_router = model_router
        active_lease_coordinator = active_router.leases
        active_lease_coordinator.attach_services(audit=active_audit, event_bus=active_event_bus)
        active_router.attach_persistence(
            ops_store=active_ops_store,
            on_config_saved=app_settings_store.sync_router_config,
        )
    else:
        router_config_path = active_settings.resolve_router_config_path()
        saved_router = consolidated_values.get("router") if isinstance(consolidated_values.get("router"), dict) else None
        migrated_from = consolidated_values.get("migrated_from") if isinstance(consolidated_values.get("migrated_from"), list) else []
        if saved_router and ("router.json" in migrated_from or consolidated_values.get("updated_at") is not None):
            initial_router_cfg = RouterConfig(
                enabled=bool(saved_router.get("enabled", active_settings.router_enabled)),
                mode=saved_router.get("mode", active_settings.router_default_mode),
                manual_model=saved_router.get("manual_model"),
                speed_quality_bias=float(saved_router.get("speed_quality_bias", 0.5)),
                keep_loaded_preference=bool(saved_router.get("keep_loaded_preference", True)),
                stickiness_margin=float(saved_router.get("stickiness_margin", 0.06)),
                allow_manual_fallback=bool(saved_router.get("allow_manual_fallback", True)),
                voice_prefer_speed=bool(saved_router.get("voice_prefer_speed", True)),
            )
        elif router_config_path is not None and router_config_path.is_file():
            initial_router_cfg = load_persisted_router_config(router_config_path)
        else:
            initial_router_cfg = RouterConfig(
                enabled=active_settings.router_enabled,
                mode=active_settings.router_default_mode,
            )
        hw_monitor = LocalHardwareMonitor(cache_ttl_seconds=active_settings.router_hardware_ttl_seconds)
        active_lease_coordinator = GpuLeaseCoordinator(
            hardware_monitor=hw_monitor,
            config=LeaseConfig(
                safety_margin_gb=float(res_cfg.get("vram_safety_margin_gb", 1.5)),
                default_ttl_seconds=float(res_cfg.get("default_lease_ttl_seconds", 120.0)),
                default_wait_timeout_seconds=float(res_cfg.get("default_wait_timeout_seconds", 15.0)),
                priorities=dict(res_cfg.get("priorities")) if isinstance(res_cfg.get("priorities"), dict) else {
                    "voice_rt": 10,
                    "chat": 20,
                    "fg_agent": 30,
                    "bg_agent": 40,
                    "memory": 40,
                },
            ),
            audit=active_audit,
            event_bus=active_event_bus,
        )
        active_router = ModelRouterService(
            discovery=OllamaModelDiscovery(
                base_url=active_settings.ollama_url,
                timeout_seconds=active_settings.ollama_health_timeout_seconds,
                cache_ttl_seconds=active_settings.router_discovery_ttl_seconds,
            ),
            default_model=active_settings.ollama_model,
            hardware_monitor=hw_monitor,
            config_path=router_config_path,
            initial_config=initial_router_cfg,
            lease_coordinator=active_lease_coordinator,
            ops_store=active_ops_store,
            on_config_saved=app_settings_store.sync_router_config,
        )

    chat_service = ChatService(
        provider=active_provider,
        settings=active_settings,
        memory_manager=active_memory,
        model_router=active_router,
        lease_coordinator=active_lease_coordinator,
    )
    active_voice_registry = voice_registry or build_default_voice_registry()
    active_voice_service = voice_service or VoiceService(
        settings=active_settings,
        registry=active_voice_registry,
        lease_coordinator=active_lease_coordinator,
        on_config_saved=app_settings_store.sync_voice_config,
    )

    # F3: Global Kill Switch & Tool Ecosystem
    active_kill_switch = KillSwitchController(audit=active_audit, event_bus=active_event_bus)
    resolved_data_dir = active_settings.resolve_data_dir()
    active_hw_monitor = getattr(active_router, "_hardware_monitor", None) or LocalHardwareMonitor()
    active_app_launcher = WindowsAppLauncher()
    active_app_adapters = build_default_app_adapter_registry()
    active_perception = ComputerPerceptionEngine()
    active_trace_log_path = (resolved_data_dir / "logs" / "traces.jsonl") if resolved_data_dir is not None else None
    active_trace_store = TraceStore(jsonl_path=active_trace_log_path)
    set_trace_store(active_trace_store)
    active_vision_service = OllamaVisionService(provider=active_provider, model_router=active_router)

    # Collega sia un localizzatore vision asincrono nativo (attivo dentro FastAPI) sia un fallback sincrono per thread.
    async def _vision_localizer_async(snapshot: object, query: str) -> dict[str, object] | None:
        frame = active_perception.frames.latest()
        if frame is None:
            return None
        try:
            return await active_vision_service.locate_target(frame, query)
        except Exception:
            return None

    def _vision_localizer_sync(snapshot: object, query: str) -> dict[str, object] | None:
        frame = active_perception.frames.latest()
        if frame is None:
            return None
        try:
            loop = asyncio.get_running_loop()
            if loop.is_running():
                return None
        except RuntimeError:
            pass
        try:
            return asyncio.run(active_vision_service.locate_target(frame, query))
        except Exception:
            return None

    active_perception.set_async_vision_localizer(_vision_localizer_async)
    active_perception.set_vision_localizer(_vision_localizer_sync)

    # F4: Web Intelligence & Isolated Browser (inizializzati prima della registrazione tool)
    active_web_policy = WebPolicy()
    active_web_fetch = SafeWebFetchClient(policy=active_web_policy)
    active_browser = IsolatedBrowserAdapter(
        data_dir=resolved_data_dir,
        policy=active_web_policy,
        kill_switch=active_kill_switch,
    )
    active_web_search = SearXNGSearchProvider(
        base_url=str(sec_cfg.get("searxng_url") or ""),
        browser_adapter=active_browser,
    )

    active_tool_registry = ToolRegistry()
    for _tool in build_fs_tools(active_path_guard):
        active_tool_registry.register(_tool)
    for _tool in build_system_tools(active_hw_monitor, active_kill_switch, launcher=active_app_launcher):
        active_tool_registry.register(_tool)
    for _tool in build_computer_autonomy_tools(
        active_path_guard,
        active_kill_switch,
        launcher=active_app_launcher,
        perception_engine=active_perception,
        app_adapters=active_app_adapters,
        vision_service=active_vision_service,
        browser_adapter=active_browser,
    ):
        active_tool_registry.register(_tool)
    active_tool_registry.register(PowerShellTool(active_kill_switch))
    active_tool_registry.register(WindowsUiAutomationTool(active_perception))
    for _tool in build_browser_tools(active_browser):
        active_tool_registry.register(_tool)
    for _tool in build_dev_tools(active_path_guard, active_kill_switch):
        active_tool_registry.register(_tool)
    for _tool in build_memory_tools(active_memory):
        active_tool_registry.register(_tool)

    active_tool_engine = ToolExecutionEngine(
        registry=active_tool_registry,
        permission_manager=active_permission_manager,
        kill_switch=active_kill_switch,
        ops_store=active_ops_store,
        audit=active_audit,
        event_bus=active_event_bus,
    )

    active_experience_store = getattr(active_memory, "experiences", None)
    active_action_bridge = ChatActionBridge(
        tool_engine=active_tool_engine,
        permission_manager=active_permission_manager,
        web_search_provider=active_web_search,
        web_fetch_client=active_web_fetch,
        browser_adapter=active_browser,
        kill_switch=active_kill_switch,
        tool_registry=active_tool_registry,
        model_provider=active_provider,
        perception_engine=active_perception,
        app_adapters=active_app_adapters,
        experience_store=active_experience_store,
    )
    chat_service.attach_action_bridge(active_action_bridge)

    # F5: Autonomous Multi-Agent Orchestrator & Persistent Tasks
    active_orchestrator = TaskOrchestrator(
        ops_store=active_ops_store,
        tool_engine=active_tool_engine,
        kill_switch=active_kill_switch,
        audit=active_audit,
        event_bus=active_event_bus,
        lease_coordinator=active_lease_coordinator,
        model_router=active_router,
        experience_store=active_experience_store,
    )
    active_action_bridge.attach_orchestrator(active_orchestrator)

    # F6: Wake Word locale CPU («Jarvis»), Turn Manager (3 modalità) & Proactivity
    wake_models_dir = (resolved_data_dir / "voice_models" / "wakeword") if resolved_data_dir is not None else None
    persisted_ww_threshold = float(consolidated_values.get("wake_word_threshold", 0.35))
    persisted_ww_confirm_frames = int(consolidated_values.get("wake_word_confirmation_frames", 2))
    persisted_ww_noise_floor = float(consolidated_values.get("wake_word_noise_floor", 0.008))
    persisted_follow_up_s = float(consolidated_values.get("follow_up_window_s", 18.0))
    active_wake_word = LocalWakeWordEngine(
        models_dir=wake_models_dir,
        threshold=persisted_ww_threshold,
        confirmation_frames=persisted_ww_confirm_frames,
        noise_floor_rms=persisted_ww_noise_floor,
    )
    app_settings_exists = app_settings_store.path is not None and app_settings_store.path.is_file()
    persisted_wake_word_enabled = (
        bool(consolidated_values["wake_word"])
        if app_settings_exists and "wake_word" in consolidated_values
        else active_settings.voice_mode == "wake_word"
    )
    active_turn_manager = VoiceTurnManager(
        mode=active_settings.voice_mode,
        voice_enabled=active_settings.voice_enabled,
        mic_enabled=bool(consolidated_values.get("microphone", True)),
        push_to_talk_enabled=bool(consolidated_values.get("push_to_talk", True)),
        wake_word_enabled=persisted_wake_word_enabled,
        follow_up_window_s=persisted_follow_up_s,
    )
    active_kill_switch.register_hook("voice_turn_manager", lambda reason: active_turn_manager.mute_emergency(reason))
    active_proactive = ProactiveEngine(
        ops_store=active_ops_store,
        event_bus=active_event_bus,
        enabled=bool(consolidated_values.get("notifications", True)),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        retry_task: asyncio.Task[object] | None = None
        scheduler_task: asyncio.Task[object] | None = None
        runtime_session_id = ""
        try:
            interrupted = await asyncio.to_thread(
                active_ops_store.mark_unclean_sessions_interrupted,
                current_instance_id=active_auth.instance_id,
            )
            runtime_session_id = await asyncio.to_thread(
                active_ops_store.start_session,
                instance_id=active_auth.instance_id,
                app_version=__version__,
                runtime_mode=active_settings.runtime_mode,
            )
            if interrupted > 0:
                await asyncio.to_thread(
                    active_ops_store.record_audit_event,
                    event_type="runtime.unclean_recovery",
                    outcome="recovered",
                    severity="warning",
                    metadata={"interrupted_sessions": interrupted},
                )
            active_event_bus.publish(
                "lifecycle.started",
                {
                    "instance_id": active_auth.instance_id,
                    "version": __version__,
                    "interrupted_sessions": interrupted,
                },
            )
        except Exception:
            logger.warning(
                "Inizializzazione sessione operations.db non riuscita",
                extra={"event": "ops_startup_error"},
            )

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

        async def _proactive_scheduler_loop() -> None:
            while True:
                try:
                    await asyncio.sleep(15.0)
                    if active_kill_switch.is_active:
                        continue
                    await asyncio.to_thread(
                        active_proactive.poll_due_items,
                        browser_adapter=active_browser,
                    )
                except asyncio.CancelledError:
                    break
                except Exception:
                    logger.warning(
                        "Ciclo di verifica timer/monitoraggi proattivi non riuscito",
                        extra={"event": "proactive_scheduler_error"},
                    )

        scheduler_task = asyncio.create_task(_proactive_scheduler_loop())
        try:
            yield
        finally:
            active_event_bus.publish(
                "lifecycle.stopping",
                {"instance_id": active_auth.instance_id},
            )
            active_event_bus.close()
            if scheduler_task is not None and not scheduler_task.done():
                scheduler_task.cancel()
                try:
                    await scheduler_task
                except asyncio.CancelledError:
                    pass
            if retry_task is not None and not retry_task.done():
                retry_task.cancel()
            await active_browser.close()
            active_wake_word.close()
            await active_voice_service.aclose()
            if isinstance(active_memory, SQLiteMemoryManager):
                active_memory.close()
            if runtime_session_id:
                try:
                    await asyncio.to_thread(
                        active_ops_store.end_session,
                        runtime_session_id,
                        status="stopped",
                        exit_reason="graceful_shutdown",
                    )
                except Exception:
                    pass
            active_ops_store.close()

    app = FastAPI(
        title=active_settings.app_name,
        version=__version__,
        description="Backend locale e indipendente per JARVIS (Chat + Voce V3 + Memoria Personale V4 + Foundation v0.4.0 F1).",
        lifespan=lifespan,
    )

    app.state.settings = active_settings
    app.state.auth_manager = active_auth
    app.state.event_bus = active_event_bus
    app.state.ops_store = active_ops_store
    app.state.audit_service = active_audit
    app.state.path_guard = active_path_guard
    app.state.permission_manager = active_permission_manager
    app.state.gpu_lease_coordinator = active_lease_coordinator
    app.state.app_settings_store = app_settings_store
    app.state.provider = active_provider
    app.state.memory_manager = active_memory
    app.state.model_router = active_router
    app.state.chat_service = chat_service
    app.state.voice_registry = active_voice_registry
    app.state.voice_service = active_voice_service
    app.state.kill_switch = active_kill_switch
    app.state.tool_registry = active_tool_registry
    app.state.tool_engine = active_tool_engine
    app.state.app_launcher = active_app_launcher
    app.state.app_adapters = active_app_adapters
    app.state.perception_engine = active_perception
    app.state.vision_service = active_vision_service
    app.state.trace_store = active_trace_store
    app.state.web_policy = active_web_policy
    app.state.web_fetch_client = active_web_fetch
    app.state.web_search_provider = active_web_search
    app.state.browser_adapter = active_browser
    app.state.task_orchestrator = active_orchestrator
    app.state.wake_word_engine = active_wake_word
    app.state.voice_turn_manager = active_turn_manager
    app.state.proactive_engine = active_proactive

    # Ordine middleware Starlette: l'ultimo aggiunto viene eseguito per primo.
    # 1) request_context_middleware (outermost) -> assegna X-Request-Id anche ai 401
    # 2) CORSMiddleware -> gestisce OPTIONS preflight e header CORS anche su errori 401
    # 3) SessionAuthMiddleware -> impone Bearer token su tutte le route /api/*
    app.add_middleware(SessionAuthMiddleware, auth_manager=active_auth)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=active_settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Accept",
            "Last-Event-ID",
            "X-Request-Id",
            "X-Jarvis-Turn-Id",
        ],
        expose_headers=[
            "X-Request-Id",
            "X-Jarvis-Instance-Id",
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
