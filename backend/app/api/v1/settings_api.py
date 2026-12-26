"""Endpoint REST unificati per la persistenza centralizzata delle impostazioni."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.memory.sqlite_manager import SQLiteMemoryManager
from app.settings_store import AppSettingsStore
from app.voice.service import VoiceService

router = APIRouter(prefix="/settings", tags=["settings"])


def _get_store(request: Request) -> AppSettingsStore:
    store = getattr(request.app.state, "app_settings_store", None)
    if not isinstance(store, AppSettingsStore):
        raise HTTPException(
            status_code=503,
            detail="Archivio impostazioni non inizializzato.",
        )
    return store


def _build_snapshot(request: Request, values: dict[str, Any], store: AppSettingsStore) -> dict[str, Any]:
    app_settings = request.app.state.settings
    voice_service = getattr(request.app.state, "voice_service", None)
    memory_manager = getattr(request.app.state, "memory_manager", None)

    voice_cfg: dict[str, Any] | None = None
    if isinstance(voice_service, VoiceService):
        voice_cfg = {
            "enabled": voice_service._settings.voice_enabled,
            "stt_provider": voice_service._settings.voice_stt_provider,
            "tts_provider": voice_service._settings.voice_tts_provider,
            "vad_provider": voice_service._settings.voice_vad_provider,
            "stt_model": voice_service._settings.voice_stt_model,
            "tts_voice": voice_service._settings.voice_tts_voice,
            "tts_speed": getattr(voice_service._settings, "voice_tts_speed", 1.0),
            "tts_volume": getattr(voice_service._settings, "voice_tts_volume", 1.0),
            "language": voice_service._settings.voice_language,
            "device": voice_service._settings.voice_device,
            "mode": voice_service._settings.voice_mode,
            "vad_threshold": voice_service._settings.voice_vad_threshold,
            "max_audio_seconds": voice_service._settings.voice_max_audio_seconds,
            "microphone_device_id": getattr(voice_service._settings, "voice_microphone_device_id", ""),
        }

    memory_policy: dict[str, Any] | None = None
    if isinstance(memory_manager, SQLiteMemoryManager):
        memory_policy = memory_manager.get_policy()

    return {
        "values": values,
        "persisted": store.path is not None and store.last_error is None,
        "settings_path": str(store.path) if store.path is not None else None,
        "storage_dir": str(app_settings.resolve_data_dir()) if app_settings.resolve_data_dir() is not None else None,
        "last_error": store.last_error,
        "corrupt_backup_path": store.corrupt_backup_path,
        "voice": voice_cfg,
        "memory_policy": memory_policy,
    }


def _extract_patch(payload: dict[str, Any]) -> dict[str, Any]:
    if "values" in payload and isinstance(payload["values"], dict):
        return payload["values"]
    return payload


@router.get("")
async def get_app_settings(request: Request) -> dict[str, Any]:
    store = _get_store(request)
    values = store.load()
    return _build_snapshot(request, values, store)


@router.put("")
async def replace_app_settings(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    store = _get_store(request)
    patch = _extract_patch(payload)
    try:
        saved = store.save(patch, replace=False)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return _build_snapshot(request, saved, store)


@router.patch("")
async def patch_app_settings(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    store = _get_store(request)
    patch = _extract_patch(payload)
    try:
        saved = store.save(patch, replace=False)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return _build_snapshot(request, saved, store)
