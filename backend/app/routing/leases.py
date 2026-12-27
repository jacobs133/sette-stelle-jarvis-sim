"""Resource Lease Manager & GpuLeaseCoordinator per JARVIS v0.4.0 (F2).

Coordina l'accesso condiviso a GPU/VRAM (e definisce la porta estendibile per
CPU, RAM e processi locali) evitando conflitti, OOM e thrashing tra:
1. Voce real-time (Push-to-Talk, STT/TTS)
2. Chat interattiva e Model Router
3. Agenti in foreground
4. Operazioni in background e memoria/embedding

Tiene conto esplicitamente che Ollama può mantenere modelli caricati in VRAM
anche dopo il completamento di una richiesta.
"""

from __future__ import annotations

import asyncio
import heapq
import logging
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from app.events.bus import EventBus
from app.routing.base import HardwareMonitor, HardwareSnapshot, ModelProfile
from app.security.audit import AuditService

logger = logging.getLogger("jarvis.leases")

ResourceKind = Literal["gpu_vram", "cpu", "ram", "local_process"]
LeaseWorkload = Literal["voice_rt", "chat", "fg_agent", "bg_agent", "memory"]
LeaseStatus = Literal["acquired", "queued", "deferred", "fallback_recommended", "denied", "released", "expired"]

DEFAULT_PRIORITY_MAP: dict[str, int] = {
    "voice_rt": 10,
    "chat": 20,
    "fg_agent": 30,
    "bg_agent": 40,
    "memory": 40,
}

_MAX_HISTORY = 100


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


@dataclass(frozen=True, slots=True)
class LeaseConfig:
    """Configurazione dinamica e sicura del coordinatore GPU/VRAM."""

    safety_margin_gb: float = 1.5
    default_ttl_seconds: float = 120.0
    max_ttl_seconds: float = 600.0
    default_wait_timeout_seconds: float = 15.0
    max_concurrent_heavy_leases: int = 1
    heavy_model_threshold_gb: float = 10.0
    priorities: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_PRIORITY_MAP))


@dataclass(slots=True)
class ResourceLease:
    """Prenotazione attiva di una risorsa hardware locale."""

    id: str
    resource: ResourceKind
    workload: LeaseWorkload
    priority: int
    owner: str
    model: str | None
    vram_reserved_gb: float
    recommended_num_ctx: int | None
    acquired_at: str
    expires_at: str
    acquired_mono: float
    expires_mono: float
    status: Literal["active", "released", "expired"] = "active"
    released_at: str | None = None
    release_reason: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "resource": self.resource,
            "workload": self.workload,
            "priority": self.priority,
            "owner": self.owner,
            "model": self.model,
            "vram_reserved_gb": round(self.vram_reserved_gb, 2),
            "recommended_num_ctx": self.recommended_num_ctx,
            "acquired_at": self.acquired_at,
            "expires_at": self.expires_at,
            "status": self.status,
            "released_at": self.released_at,
            "release_reason": self.release_reason,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True, slots=True)
class LeaseResult:
    """Esito di una richiesta di lease hardware."""

    acquired: bool
    status: LeaseStatus
    lease: ResourceLease | None
    reason: str
    wait_time_ms: float = 0.0
    recommended_num_ctx: int | None = None
    fallback_recommended: bool = False
    estimated_free_vram_gb: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "acquired": self.acquired,
            "status": self.status,
            "lease": self.lease.to_dict() if self.lease is not None else None,
            "reason": self.reason,
            "wait_time_ms": round(self.wait_time_ms, 2),
            "recommended_num_ctx": self.recommended_num_ctx,
            "fallback_recommended": self.fallback_recommended,
            "estimated_free_vram_gb": (
                round(self.estimated_free_vram_gb, 2) if self.estimated_free_vram_gb is not None else None
            ),
        }


class _WaitEntry:
    __slots__ = ("priority", "seq", "workload", "owner", "model", "requested_vram_gb", "enqueued_at", "event", "cancelled")

    def __init__(
        self,
        *,
        priority: int,
        seq: int,
        workload: LeaseWorkload,
        owner: str,
        model: str | None,
        requested_vram_gb: float,
        loop: asyncio.AbstractEventLoop | None,
    ) -> None:
        self.priority = priority
        self.seq = seq
        self.workload = workload
        self.owner = owner
        self.model = model
        self.requested_vram_gb = requested_vram_gb
        self.enqueued_at = _utc_now_iso()
        self.event = asyncio.Event()
        self.cancelled = False
        self._loop = loop

    def wake(self) -> None:
        if self._loop is not None and not self._loop.is_closed():
            try:
                self._loop.call_soon_threadsafe(self.event.set)
                return
            except RuntimeError:
                pass
        self.event.set()

    def __lt__(self, other: _WaitEntry) -> bool:
        if self.priority != other.priority:
            return self.priority < other.priority
        return self.seq < other.seq


class ResourceCoordinator(ABC):
    """Porta astratta estendibile per coordinamento futuro di CPU, RAM, GPU e processi."""

    @property
    @abstractmethod
    def resource_kind(self) -> ResourceKind:
        ...

    @abstractmethod
    def status_snapshot(self) -> dict[str, Any]:
        ...


def calibrate_num_ctx(
    *,
    requested_vram_gb: float,
    free_vram_gb: float | None,
    safety_margin_gb: float,
    default_ctx: int = 8192,
) -> int:
    """Calibra in modo prudenziale ``num_ctx`` in base al margine VRAM residuo (ottimizzato per 24 GB)."""
    if free_vram_gb is None:
        return default_ctx
    headroom = free_vram_gb - requested_vram_gb - safety_margin_gb
    if headroom >= 8.0:
        return min(32768, max(default_ctx, 16384))
    if headroom >= 4.0:
        return min(16384, max(default_ctx, 8192))
    if headroom >= 1.5:
        return 8192
    if headroom >= 0.0:
        return 4096
    return 2048


class GpuLeaseCoordinator(ResourceCoordinator):
    """Coordinatore thread-safe e async-safe delle lease GPU/VRAM locali."""

    def __init__(
        self,
        *,
        hardware_monitor: HardwareMonitor,
        config: LeaseConfig | None = None,
        audit: AuditService | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        self._hardware = hardware_monitor
        self._config = config or LeaseConfig()
        self._audit = audit
        self._event_bus = event_bus
        self._lock = threading.RLock()
        self._active: dict[str, ResourceLease] = {}
        self._history: deque[dict[str, Any]] = deque(maxlen=_MAX_HISTORY)
        self._wait_heap: list[_WaitEntry] = []
        self._seq = 0
        # Modelli attualmente residenti in VRAM secondo Ollama (/api/ps).
        self._ollama_loaded: dict[str, float] = {}
        self._last_ollama_sync: str | None = None

    @property
    def resource_kind(self) -> ResourceKind:
        return "gpu_vram"

    @property
    def config(self) -> LeaseConfig:
        with self._lock:
            return self._config

    def update_config(
        self,
        *,
        safety_margin_gb: float | None = None,
        default_ttl_seconds: float | None = None,
        default_wait_timeout_seconds: float | None = None,
        priorities: Mapping[str, int] | None = None,
    ) -> LeaseConfig:
        with self._lock:
            next_priorities = dict(self._config.priorities)
            if priorities:
                for k, v in priorities.items():
                    if k in DEFAULT_PRIORITY_MAP:
                        try:
                            next_priorities[k] = max(1, min(100, int(v)))
                        except (TypeError, ValueError):
                            pass
            self._config = LeaseConfig(
                safety_margin_gb=(
                    self._config.safety_margin_gb
                    if safety_margin_gb is None
                    else max(0.25, min(12.0, float(safety_margin_gb)))
                ),
                default_ttl_seconds=(
                    self._config.default_ttl_seconds
                    if default_ttl_seconds is None
                    else max(5.0, min(self._config.max_ttl_seconds, float(default_ttl_seconds)))
                ),
                max_ttl_seconds=self._config.max_ttl_seconds,
                default_wait_timeout_seconds=(
                    self._config.default_wait_timeout_seconds
                    if default_wait_timeout_seconds is None
                    else max(0.1, min(120.0, float(default_wait_timeout_seconds)))
                ),
                max_concurrent_heavy_leases=self._config.max_concurrent_heavy_leases,
                heavy_model_threshold_gb=self._config.heavy_model_threshold_gb,
                priorities=next_priorities,
            )
            return self._config

    def attach_services(
        self,
        *,
        audit: AuditService | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        with self._lock:
            if audit is not None:
                self._audit = audit
            if event_bus is not None:
                self._event_bus = event_bus

    def sync_ollama_models(self, models: list[ModelProfile]) -> None:
        """Aggiorna la mappa dei modelli Ollama residenti in VRAM (/api/ps)."""
        loaded: dict[str, float] = {}
        for m in models:
            if m.loaded_in_vram:
                loaded[m.name] = max(0.5, float(m.estimated_vram_gb))
        with self._lock:
            self._ollama_loaded = loaded
            self._last_ollama_sync = _utc_now_iso()

    def _priority_for(self, workload: LeaseWorkload) -> int:
        return int(self._config.priorities.get(workload, DEFAULT_PRIORITY_MAP.get(workload, 40)))

    def _publish_change(self, action: str, lease: ResourceLease | None = None, extra: dict[str, Any] | None = None) -> None:
        bus = self._event_bus
        if bus is None:
            return
        payload: dict[str, Any] = {"action": action, "active_leases": len(self._active), "queued": len(self._wait_heap)}
        if lease is not None:
            payload["lease_id"] = lease.id
            payload["workload"] = lease.workload
            payload["model"] = lease.model
            payload["vram_reserved_gb"] = round(lease.vram_reserved_gb, 2)
        if extra:
            payload.update(extra)
        try:
            bus.publish("resources.lease_changed", payload)
        except Exception:
            pass

    def _record_audit(self, event_type: str, outcome: str, lease: ResourceLease, severity: str = "info", extra: dict[str, Any] | None = None) -> None:
        audit = self._audit
        if audit is None:
            return
        meta = {
            "lease_id": lease.id,
            "workload": lease.workload,
            "priority": lease.priority,
            "model": lease.model,
            "vram_reserved_gb": round(lease.vram_reserved_gb, 2),
        }
        if extra:
            meta.update(extra)
        audit.record(
            event_type=event_type,
            outcome=outcome,
            actor=lease.owner,
            severity=severity,
            target_summary=f"{lease.resource}:{lease.model or lease.workload}",
            metadata=meta,
            publish_event=False,
        )

    def _wake_next_waiters_locked(self) -> None:
        """Sveglia i waiter in ordine di priorità dopo un rilascio o scadenza."""
        cleaned: list[_WaitEntry] = []
        while self._wait_heap:
            entry = heapq.heappop(self._wait_heap)
            if not entry.cancelled:
                cleaned.append(entry)
        for entry in cleaned:
            heapq.heappush(self._wait_heap, entry)
        if cleaned:
            cleaned[0].wake()

    def sweep_expired(self) -> int:
        """Rilascia automaticamente eventuali lease scadute per evitare leak o deadlock."""
        now_mono = time.monotonic()
        now_iso = _utc_now_iso()
        expired: list[ResourceLease] = []
        with self._lock:
            for lease_id, lease in list(self._active.items()):
                if now_mono >= lease.expires_mono:
                    lease.status = "expired"
                    lease.released_at = now_iso
                    lease.release_reason = "ttl_expired"
                    expired.append(self._active.pop(lease_id))
                    self._history.appendleft(lease.to_dict())
            if expired:
                self._wake_next_waiters_locked()

        for lease in expired:
            self._record_audit("resource.lease_expired", "expired", lease, severity="warning")
            self._publish_change("expired", lease)
        return len(expired)

    def _compute_budget_locked(self, snap: HardwareSnapshot, *, model: str | None) -> tuple[float | None, float, float]:
        """Restituisce ``(budget_disponibile_per_nuova_lease, riservata_da_lease, residente_ollama_gb)``."""
        reserved_by_leases = sum(lease.vram_reserved_gb for lease in self._active.values())
        ollama_resident_gb = sum(self._ollama_loaded.values())
        model_already_loaded = bool(model and model in self._ollama_loaded)

        if snap.vram_available_gb is None and snap.vram_total_gb is None:
            # Nessuna telemetria GPU reale disponibile: non inventiamo valori VRAM.
            return None, reserved_by_leases, ollama_resident_gb

        if snap.vram_available_gb is not None:
            # nvidia-smi include già la VRAM occupata dai modelli caricati in Ollama.
            # Se il modello richiesto è già residente, non va contato due volte nel delta.
            effective_free = snap.vram_available_gb - reserved_by_leases
            if model_already_loaded:
                effective_free += self._ollama_loaded.get(model or "", 0.0)
            return max(0.0, effective_free), reserved_by_leases, ollama_resident_gb

        assert snap.vram_total_gb is not None
        used = snap.vram_used_gb if snap.vram_used_gb is not None else ollama_resident_gb
        effective_free = snap.vram_total_gb - used - reserved_by_leases
        if model_already_loaded:
            effective_free += self._ollama_loaded.get(model or "", 0.0)
        return max(0.0, effective_free), reserved_by_leases, ollama_resident_gb

    def _can_grant_locked(
        self,
        *,
        workload: LeaseWorkload,
        priority: int,
        model: str | None,
        requested_vram_gb: float,
        snap: HardwareSnapshot,
    ) -> tuple[bool, str, float | None, bool]:
        """Verifica deterministicamente se la lease può essere concessa subito senza OOM/thrashing."""
        # Lease CPU/zero-VRAM (es. Whisper su CPU) vengono tracciate per priorità ma non bloccano la VRAM.
        if requested_vram_gb <= 0.0:
            return True, "Lease CPU/leggera concessa senza prenotazione VRAM.", None, False

        free_vram, _reserved, _ollama = self._compute_budget_locked(snap, model=model)
        cfg = self._config
        model_already_loaded = bool(model and model in self._ollama_loaded)

        # Se esiste un waiter di priorità più alta in attesa, evita starvation/inversione.
        active_waiters = [w for w in self._wait_heap if not w.cancelled]
        if active_waiters:
            top_waiter = min(active_waiters)
            if top_waiter.priority < priority:
                return False, f"In attesa di richiesta a priorità superiore ({top_waiter.workload}).", free_vram, False

        # Verifica limite di lease pesanti concorrenti (evita thrashing tra due modelli grandi su GPU).
        heavy_active = [
            l for l in self._active.values()
            if l.vram_reserved_gb >= cfg.heavy_model_threshold_gb
        ]
        if (
            requested_vram_gb >= cfg.heavy_model_threshold_gb
            and len(heavy_active) >= cfg.max_concurrent_heavy_leases
        ):
            # Se stesso modello già in uso per workload compatibile non superiamo comunque il limite concurrency.
            return (
                False,
                f"Slot GPU per modello pesante occupato ({heavy_active[0].model or heavy_active[0].workload}).",
                free_vram,
                False,
            )

        # Se non abbiamo telemetria VRAM reale, consenti in modo conservativo (con max 1 lease pesante).
        if free_vram is None:
            return True, "Telemetria VRAM non disponibile: lease tracciata in modalità conservativa.", None, False

        # Controllo OOM preventivo rispetto al margine di sicurezza.
        needed = requested_vram_gb if not model_already_loaded else min(1.0, requested_vram_gb)
        budget_after_margin = free_vram - cfg.safety_margin_gb
        if needed > budget_after_margin:
            # Se la richiesta supera la VRAM fisica totale (meno margine), consiglia subito fallback!
            if snap.vram_total_gb is not None and requested_vram_gb > (snap.vram_total_gb - cfg.safety_margin_gb):
                return (
                    False,
                    f"VRAM richiesta ({requested_vram_gb:.1f} GB) superiore alla capacità utile della GPU ({snap.vram_total_gb - cfg.safety_margin_gb:.1f} GB).",
                    free_vram,
                    True,
                )
            return (
                False,
                f"VRAM insufficiente ora ({free_vram:.1f} GB liberi, necessari {needed:.1f} GB + {cfg.safety_margin_gb:.1f} GB margine).",
                free_vram,
                True if workload != "voice_rt" else False,
            )

        return True, "VRAM disponibile e margine di sicurezza rispettato.", free_vram, False

    def _create_lease_locked(
        self,
        *,
        workload: LeaseWorkload,
        priority: int,
        owner: str,
        model: str | None,
        requested_vram_gb: float,
        ttl_seconds: float,
        free_vram: float | None,
        metadata: dict[str, Any] | None,
    ) -> ResourceLease:
        now = _utc_now()
        now_mono = time.monotonic()
        bounded_ttl = max(5.0, min(self._config.max_ttl_seconds, ttl_seconds))
        rec_ctx = (
            calibrate_num_ctx(
                requested_vram_gb=requested_vram_gb,
                free_vram_gb=free_vram,
                safety_margin_gb=self._config.safety_margin_gb,
            )
            if requested_vram_gb > 0
            else None
        )
        lease = ResourceLease(
            id=str(uuid.uuid4()),
            resource="gpu_vram" if requested_vram_gb > 0 else "cpu",
            workload=workload,
            priority=priority,
            owner=owner,
            model=model,
            vram_reserved_gb=max(0.0, float(requested_vram_gb)),
            recommended_num_ctx=rec_ctx,
            acquired_at=now.isoformat(),
            expires_at=(now + timedelta(seconds=bounded_ttl)).isoformat(),
            acquired_mono=now_mono,
            expires_mono=now_mono + bounded_ttl,
            metadata=dict(metadata) if metadata else {},
        )
        self._active[lease.id] = lease
        return lease

    def try_acquire(
        self,
        *,
        workload: LeaseWorkload,
        owner: str,
        model: str | None = None,
        requested_vram_gb: float = 0.0,
        ttl_seconds: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> LeaseResult:
        """Tentativo immediato e non bloccante di acquisizione lease GPU/VRAM."""
        self.sweep_expired()
        snap = self._hardware.snapshot(force_refresh=False)
        with self._lock:
            priority = self._priority_for(workload)
            ttl = ttl_seconds if ttl_seconds is not None else self._config.default_ttl_seconds
            ok, reason, free_vram, fallback_rec = self._can_grant_locked(
                workload=workload,
                priority=priority,
                model=model,
                requested_vram_gb=requested_vram_gb,
                snap=snap,
            )
            if not ok:
                return LeaseResult(
                    acquired=False,
                    status="fallback_recommended" if fallback_rec else "deferred",
                    lease=None,
                    reason=reason,
                    fallback_recommended=fallback_rec,
                    estimated_free_vram_gb=free_vram,
                )
            lease = self._create_lease_locked(
                workload=workload,
                priority=priority,
                owner=owner,
                model=model,
                requested_vram_gb=requested_vram_gb,
                ttl_seconds=ttl,
                free_vram=free_vram,
                metadata=metadata,
            )

        self._record_audit("resource.lease_acquired", "acquired", lease)
        self._publish_change("acquired", lease)
        return LeaseResult(
            acquired=True,
            status="acquired",
            lease=lease,
            reason=reason,
            recommended_num_ctx=lease.recommended_num_ctx,
            estimated_free_vram_gb=free_vram,
        )

    async def acquire(
        self,
        *,
        workload: LeaseWorkload,
        owner: str,
        model: str | None = None,
        requested_vram_gb: float = 0.0,
        ttl_seconds: float | None = None,
        wait_timeout_seconds: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> LeaseResult:
        """Acquisisce una lease attendendo in coda a priorità fino al timeout."""
        started = time.monotonic()
        timeout = (
            self._config.default_wait_timeout_seconds
            if wait_timeout_seconds is None
            else max(0.0, float(wait_timeout_seconds))
        )
        deadline = started + timeout

        first = self.try_acquire(
            workload=workload,
            owner=owner,
            model=model,
            requested_vram_gb=requested_vram_gb,
            ttl_seconds=ttl_seconds,
            metadata=metadata,
        )
        if first.acquired or timeout <= 0.0:
            return first

        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        with self._lock:
            self._seq += 1
            entry = _WaitEntry(
                priority=self._priority_for(workload),
                seq=self._seq,
                workload=workload,
                owner=owner,
                model=model,
                requested_vram_gb=requested_vram_gb,
                loop=loop,
            )
            heapq.heappush(self._wait_heap, entry)

        self._publish_change("queued", None, {"workload": workload, "model": model})
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                entry.event.clear()
                try:
                    await asyncio.wait_for(entry.event.wait(), timeout=min(remaining, 0.5))
                except TimeoutError:
                    pass
                attempt = self.try_acquire(
                    workload=workload,
                    owner=owner,
                    model=model,
                    requested_vram_gb=requested_vram_gb,
                    ttl_seconds=ttl_seconds,
                    metadata=metadata,
                )
                if attempt.acquired:
                    return LeaseResult(
                        acquired=True,
                        status="acquired",
                        lease=attempt.lease,
                        reason=attempt.reason,
                        wait_time_ms=(time.monotonic() - started) * 1000.0,
                        recommended_num_ctx=attempt.recommended_num_ctx,
                        estimated_free_vram_gb=attempt.estimated_free_vram_gb,
                    )
        finally:
            with self._lock:
                entry.cancelled = True
                self._wake_next_waiters_locked()

        wait_ms = (time.monotonic() - started) * 1000.0
        if self._audit is not None:
            self._audit.record(
                event_type="resource.lease_denied",
                outcome="timeout",
                actor=owner,
                severity="warning",
                target_summary=f"gpu_vram:{model or workload}",
                metadata={"workload": workload, "requested_vram_gb": round(requested_vram_gb, 2), "wait_time_ms": round(wait_ms, 1)},
                publish_event=False,
            )
        return LeaseResult(
            acquired=False,
            status="fallback_recommended" if first.fallback_recommended else "deferred",
            lease=None,
            reason=f"Timeout attesa lease GPU ({timeout:.1f}s): {first.reason}",
            wait_time_ms=wait_ms,
            fallback_recommended=True,
            estimated_free_vram_gb=first.estimated_free_vram_gb,
        )

    def release(self, lease_id: str, *, reason: str = "completed") -> bool:
        """Rilascio idempotente di una lease e risveglio della richiesta prioritaria in coda."""
        now_iso = _utc_now_iso()
        released_lease: ResourceLease | None = None
        with self._lock:
            lease = self._active.pop(lease_id, None)
            if lease is not None:
                lease.status = "released"
                lease.released_at = now_iso
                lease.release_reason = reason
                self._history.appendleft(lease.to_dict())
                released_lease = lease
                self._wake_next_waiters_locked()

        if released_lease is not None:
            self._record_audit(
                "resource.lease_released",
                "released",
                released_lease,
                extra={"release_reason": reason},
            )
            self._publish_change("released", released_lease, {"release_reason": reason})
            return True
        return False

    @asynccontextmanager
    async def lease_context(
        self,
        *,
        workload: LeaseWorkload,
        owner: str,
        model: str | None = None,
        requested_vram_gb: float = 0.0,
        ttl_seconds: float | None = None,
        wait_timeout_seconds: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AsyncIterator[LeaseResult]:
        """Context manager async garantendo rilascio su completamento, errore o cancellazione."""
        result = await self.acquire(
            workload=workload,
            owner=owner,
            model=model,
            requested_vram_gb=requested_vram_gb,
            ttl_seconds=ttl_seconds,
            wait_timeout_seconds=wait_timeout_seconds,
            metadata=metadata,
        )
        try:
            yield result
        finally:
            if result.lease is not None:
                self.release(result.lease.id, reason="context_exit")

    def list_leases(self, *, include_history: bool = True, limit: int = 40) -> dict[str, Any]:
        self.sweep_expired()
        with self._lock:
            active = [lease.to_dict() for lease in sorted(self._active.values(), key=lambda l: (l.priority, l.acquired_mono))]
            history = list(self._history)[: max(1, min(_MAX_HISTORY, limit))] if include_history else []
        return {"active": active, "history": history}

    def status_snapshot(self) -> dict[str, Any]:
        self.sweep_expired()
        snap = self._hardware.snapshot(force_refresh=False)
        with self._lock:
            free_budget, reserved, ollama_gb = self._compute_budget_locked(snap, model=None)
            active_list = [l.to_dict() for l in sorted(self._active.values(), key=lambda l: (l.priority, l.acquired_mono))]
            queue_list = [
                {
                    "workload": w.workload,
                    "priority": w.priority,
                    "owner": w.owner,
                    "model": w.model,
                    "requested_vram_gb": round(w.requested_vram_gb, 2),
                    "enqueued_at": w.enqueued_at,
                }
                for w in sorted((x for x in self._wait_heap if not x.cancelled))
            ]
            ollama_loaded = [
                {"model": name, "estimated_vram_gb": round(gb, 2)}
                for name, gb in sorted(self._ollama_loaded.items())
            ]
            cfg = self._config
            last_sync = self._last_ollama_sync

        return {
            "resource": "gpu_vram",
            "hardware": {
                "gpu_name": snap.gpu_name,
                "gpu_vendor": snap.gpu_vendor,
                "gpu_percent": snap.gpu_percent,
                "vram_total_gb": snap.vram_total_gb,
                "vram_used_gb": snap.vram_used_gb,
                "vram_available_gb": snap.vram_available_gb,
                "ram_total_gb": snap.ram_total_gb,
                "ram_used_gb": snap.ram_used_gb,
                "ram_available_gb": snap.ram_available_gb,
                "cpu_percent": snap.cpu_percent,
                "detection_source": snap.detection_source,
                "notes": list(snap.notes),
            },
            "budget": {
                "safety_margin_gb": cfg.safety_margin_gb,
                "reserved_by_leases_gb": round(reserved, 2),
                "ollama_resident_estimated_gb": round(ollama_gb, 2),
                "estimated_free_for_new_lease_gb": round(free_budget, 2) if free_budget is not None else None,
                "default_ttl_seconds": cfg.default_ttl_seconds,
                "default_wait_timeout_seconds": cfg.default_wait_timeout_seconds,
                "max_concurrent_heavy_leases": cfg.max_concurrent_heavy_leases,
            },
            "priorities": dict(cfg.priorities),
            "ollama_loaded_models": ollama_loaded,
            "last_ollama_sync": last_sync,
            "active_leases": active_list,
            "queue": queue_list,
            "extensible_resources": [
                {"kind": "gpu_vram", "status": "active", "description": "Coordinamento lease VRAM/GPU con coda a priorità."},
                {"kind": "cpu", "status": "tracking", "description": "Tracciamento lease leggere CPU (es. Whisper/VAD su CPU)."},
                {"kind": "ram", "status": "monitored", "description": "Monitoraggio reale RAM tramite psutil/OS."},
                {"kind": "local_process", "status": "planned_f3", "description": "Gestione processi locali prevista nella F3."},
            ],
        }
