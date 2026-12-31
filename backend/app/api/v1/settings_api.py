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
        "schema_version": values.get("schema_version", 2),
        "migrated_from": list(values.get("migrated_from") or []),
        "migration_backups": store.last_migration_backups,
        "persisted": store.path is not None and store.last_error is None,
        "settings_path": str(store.path) if store.path is not None else None,
        "storage_dir": str(app_settings.resolve_data_dir()) if app_settings.resolve_data_dir() is not None else None,
        "last_error": store.last_error,
        "corrupt_backup_path": store.corrupt_backup_path,
        "voice": voice_cfg,
        "memory_policy": memory_policy,
    }


def _apply_live_settings(request: Request, saved: dict[str, Any], patch: dict[str, Any]) -> None:
    perm_mgr = getattr(request.app.state, "permission_manager", None)
    if perm_mgr is not None:
        sec = saved.get("security") if isinstance(saved.get("security"), dict) else {}
        sec_patch = patch.get("security") if isinstance(patch.get("security"), dict) else {}
        update_roots = (
            list(sec.get("allowed_roots") or [])
            if ("allowed_roots" in patch or "allowed_roots" in sec_patch)
            else None
        )
        internet_on = bool(sec.get("internet_enabled", saved.get("internet", False)))
        perm_mgr.configure(
            internet_enabled=internet_on,
            approval_ttl_seconds=int(sec.get("approval_ttl_seconds", 300)),
            allowed_roots=update_roots,
            default_confirmations=bool(saved.get("confirmations", True)),
            autonomy_mode=str(saved.get("autonomy_mode", "balanced")) if "autonomy_mode" in patch else None,
        )
        if "internet" in patch or "internet_enabled" in sec_patch:
            try:
                from app.api.v1.web_api import sync_internet_policies

                sync_internet_policies(perm_mgr, internet_on, actor="user_ui")
            except Exception:
                pass

    coord = getattr(request.app.state, "gpu_lease_coordinator", None)
    if coord is not None and isinstance(saved.get("resources"), dict):
        res = saved["resources"]
        coord.update_config(
            safety_margin_gb=res.get("vram_safety_margin_gb"),
            default_ttl_seconds=res.get("default_lease_ttl_seconds"),
            default_wait_timeout_seconds=res.get("default_wait_timeout_seconds"),
            priorities=res.get("priorities") if isinstance(res.get("priorities"), dict) else None,
        )

    ww = getattr(request.app.state, "wake_word_engine", None)
    if ww is not None and any(
        k in patch for k in ("wake_word_threshold", "wake_word_confirmation_frames", "wake_word_noise_floor")
    ):
        try:
            ww.configure(
                threshold=float(saved.get("wake_word_threshold", 0.35)) if "wake_word_threshold" in patch else None,
                confirmation_frames=int(saved.get("wake_word_confirmation_frames", 2))
                if "wake_word_confirmation_frames" in patch
                else None,
                noise_floor_rms=float(saved.get("wake_word_noise_floor", 0.008))
                if "wake_word_noise_floor" in patch
                else None,
            )
        except (TypeError, ValueError):
            pass

    tm = getattr(request.app.state, "voice_turn_manager", None)
    if tm is not None and any(
        k in patch for k in ("voice", "microphone", "push_to_talk", "voice_mode", "wake_word", "follow_up_window_s")
    ):
        next_mode = saved.get("voice_mode") if "voice_mode" in patch else None
        next_wake: bool | None = None
        if "wake_word" in patch and isinstance(saved.get("wake_word"), bool):
            next_wake = saved["wake_word"]
        follow_s: float | None = None
        if "follow_up_window_s" in patch:
            try:
                follow_s = float(saved.get("follow_up_window_s", 18.0))
            except (TypeError, ValueError):
                follow_s = None
        tm.configure(
            mode=next_mode if next_mode in {"push_to_talk", "wake_word", "continuous"} else None,
            voice_enabled=bool(saved["voice"]) if "voice" in patch and isinstance(saved.get("voice"), bool) else None,
            mic_enabled=bool(saved["microphone"]) if "microphone" in patch and isinstance(saved.get("microphone"), bool) else None,
            push_to_talk_enabled=bool(saved["push_to_talk"])
            if "push_to_talk" in patch and isinstance(saved.get("push_to_talk"), bool)
            else None,
            wake_word_enabled=next_wake,
            follow_up_window_s=follow_s,
        )

    audit = getattr(request.app.state, "audit_service", None)
    if audit is not None:
        audit.record(
            event_type="settings.updated",
            outcome="updated",
            actor="user_ui",
            severity="info",
            target_summary="settings/app_settings.json",
            metadata={"keys": sorted(str(k) for k in patch.keys())[:25]},
        )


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
    voice_service = getattr(request.app.state, "voice_service", None)
    if isinstance(voice_service, VoiceService):
        await voice_service.sync_from_app_settings(saved, patch)
    _apply_live_settings(request, saved, patch)
    return _build_snapshot(request, saved, store)


@router.patch("")
async def patch_app_settings(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    store = _get_store(request)
    patch = _extract_patch(payload)
    try:
        saved = store.save(patch, replace=False)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    voice_service = getattr(request.app.state, "voice_service", None)
    if isinstance(voice_service, VoiceService):
        await voice_service.sync_from_app_settings(saved, patch)
    _apply_live_settings(request, saved, patch)
    return _build_snapshot(request, saved, store)
