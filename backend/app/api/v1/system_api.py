"""Endpoint read-only di telemetria hardware e stato operativo F1 (JARVIS v0.4.0)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from fastapi import APIRouter, Request

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/telemetry")
async def get_system_telemetry(request: Request, force_refresh: bool = False) -> dict[str, object]:
    """Restituisce telemetria reale RAM/CPU/GPU/VRAM (``None`` quando non disponibile)."""
    model_router = request.app.state.model_router
    snap = await model_router.hardware_snapshot(force_refresh=force_refresh)
    return {
        "ram_total_gb": snap.ram_total_gb,
        "ram_used_gb": snap.ram_used_gb,
        "ram_available_gb": snap.ram_available_gb,
        "cpu_percent": snap.cpu_percent,
        "gpu_name": snap.gpu_name,
        "gpu_vendor": snap.gpu_vendor,
        "gpu_percent": snap.gpu_percent,
        "vram_total_gb": snap.vram_total_gb,
        "vram_used_gb": snap.vram_used_gb,
        "vram_available_gb": snap.vram_available_gb,
        "detection_source": snap.detection_source,
        "notes": list(snap.notes),
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/operations/status")
async def get_operations_status(request: Request) -> dict[str, object]:
    """Restituisce lo stato di integrità e i contatori di ``operations.db`` (nessun dato sensibile)."""
    ops_store = request.app.state.ops_store
    stats = await asyncio.to_thread(ops_store.stats)
    return {
        "instance_id": request.app.state.auth_manager.instance_id,
        **stats,
    }
