"""Orchestratore centrale dell'Intelligent Model Router di JARVIS (v0.3.0)."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from collections import deque
from dataclasses import asdict
from pathlib import Path

from app.routing.base import (
    DiscoverySnapshot,
    HardwareMonitor,
    HardwareSnapshot,
    InputMode,
    ModelDiscoveryProvider,
    RouterConfig,
    RoutingDecision,
    RoutingLogEntry,
    TASK_CATEGORY_LABELS,
)
from app.routing.classifier import classify_task
from app.routing.hardware import LocalHardwareMonitor
from app.routing.leases import GpuLeaseCoordinator
from app.routing.selector import ModelSelectionEngine

logger = logging.getLogger("jarvis.router")

_MAX_LOG_ENTRIES = 100


def load_persisted_router_config(config_path: Path | None) -> RouterConfig:
    if config_path is None or not config_path.is_file():
        return RouterConfig()
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return RouterConfig()
        mode = str(raw.get("mode", "auto")).lower()
        if mode not in {"auto", "speed", "quality", "manual"}:
            mode = "auto"
        manual = raw.get("manual_model")
        manual_clean = str(manual).strip() if isinstance(manual, str) and manual.strip() else None
        bias = float(raw.get("speed_quality_bias", 0.5))
        margin = float(raw.get("stickiness_margin", 0.06))
        return RouterConfig(
            enabled=bool(raw.get("enabled", True)),
            mode=mode,  # type: ignore[arg-type]
            manual_model=manual_clean,
            speed_quality_bias=max(0.0, min(1.0, bias)),
            keep_loaded_preference=bool(raw.get("keep_loaded_preference", True)),
            stickiness_margin=max(0.0, min(0.25, margin)),
            allow_manual_fallback=bool(raw.get("allow_manual_fallback", True)),
            voice_prefer_speed=bool(raw.get("voice_prefer_speed", True)),
        )
    except (OSError, ValueError, TypeError):
        return RouterConfig()


def save_persisted_router_config(config_path: Path | None, config: RouterConfig) -> None:
    if config_path is None:
        return
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = config_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(asdict(config), indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(config_path)


class ModelRouterService:
    """Coordina discovery modelli, hardware awareness, lease GPU, classificazione, selezione e log sicuri."""

    def __init__(
        self,
        *,
        discovery: ModelDiscoveryProvider,
        default_model: str,
        hardware_monitor: HardwareMonitor | None = None,
        selector: ModelSelectionEngine | None = None,
        config_path: Path | None = None,
        initial_config: RouterConfig | None = None,
        lease_coordinator: GpuLeaseCoordinator | None = None,
        ops_store: object | None = None,
        on_config_saved: object | None = None,
    ) -> None:
        self._discovery = discovery
        self._default_model = default_model.strip()
        self._hardware: HardwareMonitor = hardware_monitor or LocalHardwareMonitor()
        self._selector = selector or ModelSelectionEngine()
        self._config_path = config_path
        self._config: RouterConfig = (
            initial_config if initial_config is not None else load_persisted_router_config(config_path)
        )
        self._leases: GpuLeaseCoordinator = lease_coordinator or GpuLeaseCoordinator(
            hardware_monitor=self._hardware
        )
        self._ops_store = ops_store
        self._on_config_saved = on_config_saved
        self._state_lock = threading.Lock()
        self._last_decision: RoutingDecision | None = None
        self._last_used_model: str | None = None
        self._logs: deque[RoutingLogEntry] = deque(maxlen=_MAX_LOG_ENTRIES)

    @property
    def leases(self) -> GpuLeaseCoordinator:
        return self._leases

    @property
    def hardware_monitor(self) -> HardwareMonitor:
        return self._hardware

    @property
    def config(self) -> RouterConfig:
        with self._state_lock:
            return self._config

    @property
    def config_persisted(self) -> bool:
        return self._config_path is not None and self._config_path.is_file()

    @property
    def last_decision(self) -> RoutingDecision | None:
        with self._state_lock:
            return self._last_decision

    @property
    def last_used_model(self) -> str | None:
        with self._state_lock:
            return self._last_used_model

    def attach_persistence(self, *, ops_store: object | None = None, on_config_saved: object | None = None) -> None:
        if ops_store is not None:
            self._ops_store = ops_store
        if on_config_saved is not None:
            self._on_config_saved = on_config_saved

    def update_config(
        self,
        *,
        enabled: bool | None = None,
        mode: str | None = None,
        manual_model: str | None = None,
        clear_manual_model: bool = False,
        speed_quality_bias: float | None = None,
        keep_loaded_preference: bool | None = None,
        stickiness_margin: float | None = None,
        allow_manual_fallback: bool | None = None,
        voice_prefer_speed: bool | None = None,
    ) -> RouterConfig:
        with self._state_lock:
            cur = self._config
            next_mode = mode if mode in {"auto", "speed", "quality", "manual"} else cur.mode
            next_manual = cur.manual_model
            if clear_manual_model:
                next_manual = None
            elif manual_model is not None:
                cleaned = manual_model.strip()
                next_manual = cleaned or None

            updated = RouterConfig(
                enabled=cur.enabled if enabled is None else enabled,
                mode=next_mode,  # type: ignore[arg-type]
                manual_model=next_manual,
                speed_quality_bias=(
                    cur.speed_quality_bias
                    if speed_quality_bias is None
                    else max(0.0, min(1.0, speed_quality_bias))
                ),
                keep_loaded_preference=(
                    cur.keep_loaded_preference
                    if keep_loaded_preference is None
                    else keep_loaded_preference
                ),
                stickiness_margin=(
                    cur.stickiness_margin
                    if stickiness_margin is None
                    else max(0.0, min(0.25, stickiness_margin))
                ),
                allow_manual_fallback=(
                    cur.allow_manual_fallback
                    if allow_manual_fallback is None
                    else allow_manual_fallback
                ),
                voice_prefer_speed=(
                    cur.voice_prefer_speed if voice_prefer_speed is None else voice_prefer_speed
                ),
            )
            self._config = updated

        save_persisted_router_config(self._config_path, updated)
        if callable(self._on_config_saved):
            try:
                self._on_config_saved(asdict(updated))
            except Exception:
                pass
        return updated

    async def discover(self, *, force_refresh: bool = False) -> DiscoverySnapshot:
        snap = await self._discovery.discover(force_refresh=force_refresh)
        if snap.ollama_available:
            self._leases.sync_ollama_models(snap.models)
        return snap

    async def estimate_model_vram(self, model_name: str) -> float:
        """Stima la VRAM richiesta per un modello usando la discovery Ollama corrente."""
        clean = model_name.strip()
        if not clean:
            return 4.0
        snap = await self._discovery.discover(force_refresh=False)
        if snap.ollama_available:
            self._leases.sync_ollama_models(snap.models)
            for item in snap.models:
                if item.name == clean:
                    return max(0.5, float(item.estimated_vram_gb))
        return 6.0

    async def hardware_snapshot(self, *, force_refresh: bool = False) -> HardwareSnapshot:
        return await asyncio.to_thread(self._hardware.snapshot, force_refresh=force_refresh)

    async def select_vision_model(self) -> tuple[str | None, str]:
        """Seleziona un modello locale installato con reale capacità vision evitando conflitti VRAM.

        Non scarica mai modelli automaticamente e non finge supporto vision su modelli testuali.
        """
        discovery, hardware = await asyncio.gather(
            self._discovery.discover(force_refresh=False),
            asyncio.to_thread(self._hardware.snapshot, force_refresh=False),
        )
        if not discovery.ollama_available:
            return None, discovery.error or "Ollama non raggiungibile per selezionare un modello vision."

        vision_models = [m for m in discovery.models if m.available and m.multimodal]
        if not vision_models:
            return None, (
                "Nessun modello vision multimodale rilevato in Ollama "
                "(installa manualmente un modello compatibile come 'qwen2.5vl:7b' o 'llava' se desiderato; "
                "JARVIS non scarica modelli automaticamente)."
            )

        # Ordina privilegiando: già in VRAM -> entra nella VRAM libera senza sfrattare il modello principale -> qualità/velocità.
        vram_free = hardware.vram_available_gb if hardware else None
        ram_free = hardware.ram_available_gb if hardware else None

        def _score_vision(m: object) -> tuple[int, int, float]:
            loaded = 1 if getattr(m, "loaded_in_vram", False) else 0
            est_vram = float(getattr(m, "estimated_vram_gb", 6.0))
            fits_free = 1 if (vram_free is None or est_vram <= vram_free) else 0
            if ram_free is not None and fits_free == 0 and est_vram > ram_free:
                fits_free = -1
            # Preferisce un modello efficiente che non entri in conflitto VRAM col modello principale (es. Qwen 3.5 27B).
            efficiency = float(getattr(m, "speed_tier", 0.5)) * 0.55 + float(getattr(m, "quality_tier", 0.5)) * 0.45
            return (loaded, fits_free, efficiency)

        vision_models.sort(key=_score_vision, reverse=True)
        chosen = vision_models[0]
        if chosen.loaded_in_vram:
            reason = f"Modello vision '{chosen.name}' già caricato in VRAM."
        elif vram_free is not None and chosen.estimated_vram_gb <= vram_free:
            reason = f"Modello vision '{chosen.name}' compatibile con la VRAM libera ({vram_free:.1f} GB)."
        elif vram_free is not None:
            reason = (
                f"Modello vision '{chosen.name}' selezionato con attenzione VRAM "
                f"(stimati {chosen.estimated_vram_gb:.1f} GB vs {vram_free:.1f} GB liberi; possibile swap/offload)."
            )
        else:
            reason = f"Modello vision locale '{chosen.name}' selezionato."
        return chosen.name, reason

    async def route_request(
        self,
        *,
        message: str,
        history_chars: int = 0,
        memory_items_count: int = 0,
        is_memory_recall_query: bool = False,
        input_mode: InputMode = "text",
        explicit_model_override: str | None = None,
        record_log: bool = True,
        purpose_hint: str | None = None,
    ) -> RoutingDecision:
        """Esegue classificazione, rilevamento risorse, sync VRAM Ollama e selezione del modello."""
        cfg = self.config
        norm_purpose = (purpose_hint or "").strip().lower()
        if explicit_model_override and explicit_model_override.strip():
            # Override per singola richiesta ha sempre priorità massima.
            cfg = RouterConfig(
                enabled=True,
                mode="manual",
                manual_model=explicit_model_override.strip(),
                speed_quality_bias=cfg.speed_quality_bias,
                keep_loaded_preference=cfg.keep_loaded_preference,
                stickiness_margin=cfg.stickiness_margin,
                allow_manual_fallback=cfg.allow_manual_fallback,
                voice_prefer_speed=cfg.voice_prefer_speed,
            )
        elif cfg.mode == "auto" and norm_purpose in {"fast", "classification", "extraction"}:
            cfg = RouterConfig(
                enabled=cfg.enabled,
                mode="speed",
                manual_model=cfg.manual_model,
                speed_quality_bias=min(cfg.speed_quality_bias, 0.25),
                keep_loaded_preference=cfg.keep_loaded_preference,
                stickiness_margin=cfg.stickiness_margin,
                allow_manual_fallback=cfg.allow_manual_fallback,
                voice_prefer_speed=True,
            )

        task = classify_task(
            message,
            history_chars=history_chars,
            memory_items_count=memory_items_count,
            is_memory_recall_query=is_memory_recall_query,
            input_mode=input_mode,
        )

        # Se il router automatico è disattivato e non c'è override esplicito, usa default / manual.
        if not cfg.enabled and not explicit_model_override:
            fallback_model = cfg.manual_model if (cfg.mode == "manual" and cfg.manual_model) else self._default_model
            decision = RoutingDecision(
                selected_model=fallback_model,
                provider="ollama",
                mode=cfg.mode,
                classification=task,
                reason=f"Selezione automatica disattivata: utilizzo di {fallback_model}.",
                selection_time_ms=0.0,
                fallback_models=(),
                candidates=(),
            )
            if record_log:
                self.record_decision(decision)
            return decision

        discovery, hardware = await asyncio.gather(
            self._discovery.discover(force_refresh=False),
            asyncio.to_thread(self._hardware.snapshot, force_refresh=False),
        )
        if discovery.ollama_available:
            self._leases.sync_ollama_models(discovery.models)

        with self._state_lock:
            last_used = self._last_used_model

        decision = self._selector.select(
            task=task,
            models=discovery.models,
            config=cfg,
            default_model=self._default_model,
            hardware=hardware,
            last_used_model=last_used,
        )

        if record_log:
            self.record_decision(decision)
        return decision

    def record_decision(
        self,
        decision: RoutingDecision,
        *,
        actual_model: str | None = None,
        fallback_used: bool | None = None,
        fallback_reason: str | None = None,
    ) -> RoutingLogEntry:
        """Registra solo metadati tecnici: nessun testo utente, memoria o token."""
        chosen = actual_model or decision.selected_model
        fb_used = decision.fallback_used if fallback_used is None else fallback_used
        fb_reason = fallback_reason if fallback_reason is not None else decision.fallback_reason
        hw = decision.hardware
        alternatives = [
            cand.model for cand in decision.candidates if cand.model != chosen
        ][:4]

        entry = RoutingLogEntry(
            id=str(uuid.uuid4()),
            timestamp=decision.decided_at,
            task_category=decision.classification.category,
            complexity=decision.classification.complexity,
            input_mode=decision.classification.input_mode,
            mode=decision.mode,
            selected_model=chosen,
            provider=decision.provider,
            alternatives=alternatives,
            reason=fb_reason if (fb_used and fb_reason) else decision.reason,
            selection_time_ms=decision.selection_time_ms,
            fallback_used=fb_used,
            fallback_reason=fb_reason,
            vram_available_gb=hw.vram_available_gb if hw else None,
            ram_available_gb=hw.ram_available_gb if hw else None,
            gpu_percent=hw.gpu_percent if hw else None,
            cpu_percent=hw.cpu_percent if hw else None,
            memory_items_count=decision.classification.memory_items_count,
        )

        with self._state_lock:
            self._last_decision = decision
            self._last_used_model = chosen
            self._logs.appendleft(entry)

        # Persistenza tecnica in operations.db (nessun contenuto conversazionale).
        record_fn = getattr(self._ops_store, "record_routing_history", None)
        if callable(record_fn) and getattr(self._ops_store, "enabled", False):
            try:
                record_fn(
                    {
                        "id": entry.id,
                        "timestamp": entry.timestamp,
                        "task_category": entry.task_category,
                        "complexity": entry.complexity,
                        "input_mode": entry.input_mode,
                        "mode": entry.mode,
                        "selected_model": entry.selected_model,
                        "provider": entry.provider,
                        "selection_time_ms": entry.selection_time_ms,
                        "fallback_used": entry.fallback_used,
                        "vram_available_gb": entry.vram_available_gb,
                        "ram_available_gb": entry.ram_available_gb,
                        "gpu_percent": entry.gpu_percent,
                        "cpu_percent": entry.cpu_percent,
                    }
                )
            except Exception:
                pass

        logger.info(
            "Decisione Model Router",
            extra={
                "event": "router_decision",
                "task_category": entry.task_category,
                "task_label": TASK_CATEGORY_LABELS.get(entry.task_category, entry.task_category),
                "mode": entry.mode,
                "model": entry.selected_model,
                "provider": entry.provider,
                "selection_time_ms": entry.selection_time_ms,
                "fallback_used": entry.fallback_used,
            },
        )
        return entry

    def mark_model_used(self, model_name: str) -> None:
        cleaned = model_name.strip()
        if cleaned:
            with self._state_lock:
                self._last_used_model = cleaned

    def get_logs(self, *, limit: int = 40) -> list[RoutingLogEntry]:
        safe_limit = max(1, min(_MAX_LOG_ENTRIES, limit))
        with self._state_lock:
            return list(self._logs)[:safe_limit]

    def clear_logs(self) -> None:
        with self._state_lock:
            self._logs.clear()
