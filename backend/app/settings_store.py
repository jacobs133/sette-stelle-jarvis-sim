"""Archivio persistente centralizzato, versionato e atomico per le impostazioni di JARVIS (v0.4.0 F2).

Consolida in un unico archivio canonico ``<JARVIS_DATA_DIR>/settings/app_settings.json``:
- preferenze applicative generali, chat, privacy e vocali (senza duplicare chiavi),
- configurazione dell'Intelligent Model Router (ex ``router.json``),
- impostazioni del motore vocale (ex ``voice.json``),
- preferenze updater compatibili con Tauri (ex ``updater.json``),
- configurazione del Resource Lease Manager (priorità, margine VRAM, TTL),
- configurazione di sicurezza (allowlist Path Guard, internet_enabled=False, TTL approvazioni).

Caratteristiche:
- Schema versionato (v2) con migrazione automatica non distruttiva da v1 e file legacy.
- Backup preventivo in ``settings/backups/`` prima di ogni migrazione.
- Scrittura atomica (file temporaneo + fsync + os.replace) protetta da lock.
- Validazione e clamping rigorosi su ogni sezione e campo.
- I database ``memory.db``, ``conversations.db`` e ``operations.db`` restano separati.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.settings")

APP_SETTINGS_SCHEMA_VERSION = 2

_ALLOWED_THEMES = frozenset({"dark", "light", "system"})
_ALLOWED_STARTUPS = frozenset({"home", "chat", "memory"})
_ALLOWED_ADAPTERS = frozenset({"http", "mock"})
_ALLOWED_VOICE_MODES = frozenset({"push_to_talk", "wake_word", "continuous"})
_ALLOWED_LOG_LEVELS = frozenset({"off", "errors", "metadata"})
_ALLOWED_ROUTER_MODES = frozenset({"auto", "speed", "quality", "manual"})
_ALLOWED_VOICE_DEVICES = frozenset({"cpu", "cuda", "auto"})
_ALLOWED_AUTONOMY_MODES = frozenset({"conservative", "balanced", "autonomous"})

DEFAULT_ROUTER_SETTINGS: dict[str, Any] = {
    "enabled": True,
    "mode": "auto",
    "manual_model": None,
    "speed_quality_bias": 0.5,
    "keep_loaded_preference": True,
    "stickiness_margin": 0.06,
    "allow_manual_fallback": True,
    "voice_prefer_speed": True,
}

DEFAULT_UPDATER_SETTINGS: dict[str, Any] = {
    "auto_check_on_start": True,
    "auto_install": False,
    "check_interval_hours": 6,
}

DEFAULT_RESOURCES_SETTINGS: dict[str, Any] = {
    "vram_safety_margin_gb": 1.5,
    "default_lease_ttl_seconds": 120.0,
    "default_wait_timeout_seconds": 15.0,
    "priorities": {
        "voice_rt": 10,
        "chat": 20,
        "fg_agent": 30,
        "bg_agent": 40,
        "memory": 40,
    },
}

DEFAULT_SECURITY_SETTINGS: dict[str, Any] = {
    "internet_enabled": False,
    "approval_ttl_seconds": 300,
    "allowed_roots": [],
    "searxng_url": "",
}

# Solo chiavi non già presenti nei campi flat top-level (zero duplicazione).
DEFAULT_VOICE_ENGINE_SETTINGS: dict[str, Any] = {
    "stt_provider": "disabled",
    "tts_provider": "disabled",
    "vad_provider": "disabled",
    "stt_model": "small",
    "device": "cpu",
}

DEFAULT_APP_SETTINGS: dict[str, Any] = {
    "schema_version": APP_SETTINGS_SCHEMA_VERSION,
    "ui_language": "it",
    "theme": "dark",
    "startup": "home",
    "adapter": "http",
    "endpoint": "http://127.0.0.1:8000",
    "offline": False,
    "internet": False,
    "provider": "ollama",
    "model": "qwen3.5:27b",
    "temperature": 0.4,
    "context": 8192,
    "retention": 90,
    "logging": "metadata",
    "confirmations": True,
    "microphone": True,
    "voice": True,
    "push_to_talk": True,
    "wake_word": False,
    "voice_language": "it",
    "voice_mode": "push_to_talk",
    "tts_voice": "it_IT-paola-medium",
    "tts_speed": 1.0,
    "tts_volume": 1.0,
    "microphone_device_id": "",
    "voice_max_audio_seconds": 30,
    "vad_threshold": 0.5,
    "wake_word_threshold": 0.35,
    "wake_word_confirmation_frames": 2,
    "wake_word_noise_floor": 0.008,
    "follow_up_window_s": 18.0,
    "autonomy_mode": "balanced",
    "chat_show_memory_hint": True,
    "chat_history_window": 0,  # 0 = invia tutta la cronologia disponibile (con budgeting backend)
    "router": dict(DEFAULT_ROUTER_SETTINGS),
    "updater": dict(DEFAULT_UPDATER_SETTINGS),
    "resources": {
        **DEFAULT_RESOURCES_SETTINGS,
        "priorities": dict(DEFAULT_RESOURCES_SETTINGS["priorities"]),
    },
    "security": {
        **DEFAULT_SECURITY_SETTINGS,
        "allowed_roots": [],
    },
    "voice_engine": dict(DEFAULT_VOICE_ENGINE_SETTINGS),
    "migrated_from": [],
    "updated_at": None,
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clamp_float(value: Any, low: float, high: float, fallback: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return fallback
    if num != num:  # NaN
        return fallback
    return max(low, min(high, num))


def _clamp_int(value: Any, low: int, high: int, fallback: int) -> int:
    try:
        if isinstance(value, bool):
            return fallback
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, num))


def _clone_defaults() -> dict[str, Any]:
    data = dict(DEFAULT_APP_SETTINGS)
    data["router"] = dict(DEFAULT_ROUTER_SETTINGS)
    data["updater"] = dict(DEFAULT_UPDATER_SETTINGS)
    data["resources"] = {
        **DEFAULT_RESOURCES_SETTINGS,
        "priorities": dict(DEFAULT_RESOURCES_SETTINGS["priorities"]),
    }
    data["security"] = {
        **DEFAULT_SECURITY_SETTINGS,
        "allowed_roots": [],
    }
    data["voice_engine"] = dict(DEFAULT_VOICE_ENGINE_SETTINGS)
    data["migrated_from"] = []
    return data


def _validate_router_section(raw: Any, base: dict[str, Any]) -> dict[str, Any]:
    out = dict(DEFAULT_ROUTER_SETTINGS)
    out.update(base)
    if not isinstance(raw, dict):
        return out
    if "enabled" in raw and isinstance(raw["enabled"], bool):
        out["enabled"] = raw["enabled"]
    if "mode" in raw and str(raw["mode"]).lower() in _ALLOWED_ROUTER_MODES:
        out["mode"] = str(raw["mode"]).lower()
    if "manual_model" in raw:
        val = raw["manual_model"]
        out["manual_model"] = str(val).strip()[:120] if isinstance(val, str) and val.strip() else None
    if "speed_quality_bias" in raw:
        out["speed_quality_bias"] = round(_clamp_float(raw["speed_quality_bias"], 0.0, 1.0, float(out["speed_quality_bias"])), 2)
    if "stickiness_margin" in raw:
        out["stickiness_margin"] = round(_clamp_float(raw["stickiness_margin"], 0.0, 0.25, float(out["stickiness_margin"])), 3)
    for key in ("keep_loaded_preference", "allow_manual_fallback", "voice_prefer_speed"):
        if key in raw and isinstance(raw[key], bool):
            out[key] = raw[key]
    return out


def _validate_updater_section(raw: Any, base: dict[str, Any]) -> dict[str, Any]:
    out = dict(DEFAULT_UPDATER_SETTINGS)
    out.update(base)
    if not isinstance(raw, dict):
        return out
    # Supporta sia camelCase (updater.json di Tauri) sia snake_case.
    for snake, camel in (("auto_check_on_start", "autoCheckOnStart"), ("auto_install", "autoInstall")):
        if snake in raw and isinstance(raw[snake], bool):
            out[snake] = raw[snake]
        elif camel in raw and isinstance(raw[camel], bool):
            out[snake] = raw[camel]
    if "check_interval_hours" in raw:
        out["check_interval_hours"] = _clamp_int(raw["check_interval_hours"], 1, 168, int(out["check_interval_hours"]))
    elif "checkIntervalHours" in raw:
        out["check_interval_hours"] = _clamp_int(raw["checkIntervalHours"], 1, 168, int(out["check_interval_hours"]))
    return out


def _validate_resources_section(raw: Any, base: dict[str, Any]) -> dict[str, Any]:
    out = {
        **DEFAULT_RESOURCES_SETTINGS,
        "priorities": dict(DEFAULT_RESOURCES_SETTINGS["priorities"]),
    }
    if base:
        for k, v in base.items():
            if k == "priorities" and isinstance(v, dict):
                out["priorities"].update(v)
            else:
                out[k] = v
    if not isinstance(raw, dict):
        return out
    if "vram_safety_margin_gb" in raw:
        out["vram_safety_margin_gb"] = round(
            _clamp_float(raw["vram_safety_margin_gb"], 0.25, 12.0, float(out["vram_safety_margin_gb"])), 2
        )
    if "default_lease_ttl_seconds" in raw:
        out["default_lease_ttl_seconds"] = round(
            _clamp_float(raw["default_lease_ttl_seconds"], 5.0, 600.0, float(out["default_lease_ttl_seconds"])), 1
        )
    if "default_wait_timeout_seconds" in raw:
        out["default_wait_timeout_seconds"] = round(
            _clamp_float(raw["default_wait_timeout_seconds"], 0.1, 120.0, float(out["default_wait_timeout_seconds"])), 1
        )
    if "priorities" in raw and isinstance(raw["priorities"], dict):
        for workload in DEFAULT_RESOURCES_SETTINGS["priorities"]:
            if workload in raw["priorities"]:
                out["priorities"][workload] = _clamp_int(
                    raw["priorities"][workload], 1, 100, int(out["priorities"][workload])
                )
    return out


def _validate_security_section(raw: Any, base: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        **DEFAULT_SECURITY_SETTINGS,
        "allowed_roots": list(base.get("allowed_roots", [])) if base else [],
    }
    if base:
        for k in ("internet_enabled", "approval_ttl_seconds", "searxng_url"):
            if k in base:
                out[k] = base[k]
    if not isinstance(raw, dict):
        return out
    if "internet_enabled" in raw and isinstance(raw["internet_enabled"], bool):
        out["internet_enabled"] = raw["internet_enabled"]
    if "approval_ttl_seconds" in raw:
        out["approval_ttl_seconds"] = _clamp_int(
            raw["approval_ttl_seconds"], 30, 3600, int(out["approval_ttl_seconds"])
        )
    if "searxng_url" in raw and isinstance(raw["searxng_url"], str):
        cleaned_url = raw["searxng_url"].strip()[:400]
        if "\x00" not in cleaned_url:
            out["searxng_url"] = cleaned_url
    if "allowed_roots" in raw and isinstance(raw["allowed_roots"], list):
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in raw["allowed_roots"]:
            if isinstance(item, str):
                trimmed = item.strip()[:512]
                if trimmed and "\x00" not in trimmed and trimmed not in seen:
                    seen.add(trimmed)
                    cleaned.append(trimmed)
        out["allowed_roots"] = cleaned[:32]
    return out


def _validate_voice_engine_section(raw: Any, base: dict[str, Any]) -> dict[str, Any]:
    out = dict(DEFAULT_VOICE_ENGINE_SETTINGS)
    out.update(base)
    if not isinstance(raw, dict):
        return out
    for key in ("stt_provider", "tts_provider", "vad_provider"):
        if key in raw and isinstance(raw[key], str) and raw[key].strip():
            out[key] = raw[key].strip().lower()[:64]
    if "stt_model" in raw and isinstance(raw["stt_model"], str) and raw["stt_model"].strip():
        out["stt_model"] = raw["stt_model"].strip()[:160]
    if "device" in raw and str(raw["device"]).lower() in _ALLOWED_VOICE_DEVICES:
        out["device"] = str(raw["device"]).lower()
    return out


def validate_app_settings(raw: dict[str, Any], *, base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Unisce in modo sicuro ``raw`` sopra ``base`` (o i default) validando ogni campo e sezione."""
    merged: dict[str, Any] = _clone_defaults()
    if base:
        for k, v in base.items():
            if k in {"router", "updater", "resources", "security", "voice_engine"} and isinstance(v, dict):
                merged[k] = dict(v)
                if k == "resources" and isinstance(v.get("priorities"), dict):
                    merged[k]["priorities"] = dict(v["priorities"])
                if k == "security" and isinstance(v.get("allowed_roots"), list):
                    merged[k]["allowed_roots"] = list(v["allowed_roots"])
            elif k == "migrated_from" and isinstance(v, list):
                merged[k] = list(v)
            else:
                merged[k] = v

    # Campi stringa enumerati.
    if "theme" in raw and str(raw["theme"]) in _ALLOWED_THEMES:
        merged["theme"] = str(raw["theme"])
    if "startup" in raw and str(raw["startup"]) in _ALLOWED_STARTUPS:
        merged["startup"] = str(raw["startup"])
    if "adapter" in raw and str(raw["adapter"]) in _ALLOWED_ADAPTERS:
        merged["adapter"] = str(raw["adapter"])
    if "voice_mode" in raw and str(raw["voice_mode"]) in _ALLOWED_VOICE_MODES:
        merged["voice_mode"] = str(raw["voice_mode"])
    if "logging" in raw and str(raw["logging"]) in _ALLOWED_LOG_LEVELS:
        merged["logging"] = str(raw["logging"])
    if "autonomy_mode" in raw and str(raw["autonomy_mode"]).strip().lower() in _ALLOWED_AUTONOMY_MODES:
        merged["autonomy_mode"] = str(raw["autonomy_mode"]).strip().lower()

    # Campi stringa liberi con trim e lunghezza sensata.
    str_limits = {
        "ui_language": 16,
        "endpoint": 240,
        "provider": 64,
        "model": 120,
        "voice_language": 16,
        "tts_voice": 120,
        "microphone_device_id": 256,
    }
    for key, max_len in str_limits.items():
        if key in raw and isinstance(raw[key], str):
            val = raw[key].strip()[:max_len]
            if key in ("ui_language", "voice_language"):
                val = val.lower() or "it"
            if key == "endpoint" and not val:
                continue
            merged[key] = val

    # Booleani.
    for key in (
        "offline",
        "internet",
        "confirmations",
        "microphone",
        "voice",
        "push_to_talk",
        "wake_word",
        "chat_show_memory_hint",
    ):
        if key in raw and isinstance(raw[key], bool):
            merged[key] = raw[key]

    # Numeri con clamping sicuro.
    if "temperature" in raw:
        merged["temperature"] = round(_clamp_float(raw["temperature"], 0.0, 2.0, float(merged["temperature"])), 2)
    if "context" in raw:
        merged["context"] = _clamp_int(raw["context"], 512, 262_144, int(merged["context"]))
    if "retention" in raw:
        merged["retention"] = _clamp_int(raw["retention"], 0, 3650, int(merged["retention"]))
    if "tts_speed" in raw:
        merged["tts_speed"] = round(_clamp_float(raw["tts_speed"], 0.6, 1.6, float(merged["tts_speed"])), 2)
    if "tts_volume" in raw:
        merged["tts_volume"] = round(_clamp_float(raw["tts_volume"], 0.0, 1.0, float(merged["tts_volume"])), 2)
    if "vad_threshold" in raw:
        merged["vad_threshold"] = round(_clamp_float(raw["vad_threshold"], 0.05, 0.95, float(merged["vad_threshold"])), 2)
    if "wake_word_threshold" in raw:
        merged["wake_word_threshold"] = round(
            _clamp_float(raw["wake_word_threshold"], 0.15, 0.95, float(merged["wake_word_threshold"])), 2
        )
    if "wake_word_confirmation_frames" in raw:
        merged["wake_word_confirmation_frames"] = _clamp_int(
            raw["wake_word_confirmation_frames"], 1, 5, int(merged["wake_word_confirmation_frames"])
        )
    if "wake_word_noise_floor" in raw:
        merged["wake_word_noise_floor"] = round(
            _clamp_float(raw["wake_word_noise_floor"], 0.0, 0.25, float(merged["wake_word_noise_floor"])), 4
        )
    if "follow_up_window_s" in raw:
        merged["follow_up_window_s"] = round(
            _clamp_float(raw["follow_up_window_s"], 5.0, 120.0, float(merged["follow_up_window_s"])), 1
        )
    if "voice_max_audio_seconds" in raw:
        merged["voice_max_audio_seconds"] = _clamp_int(
            raw["voice_max_audio_seconds"], 5, 300, int(merged["voice_max_audio_seconds"])
        )
    if "chat_history_window" in raw:
        merged["chat_history_window"] = _clamp_int(
            raw["chat_history_window"], 0, 2000, int(merged["chat_history_window"])
        )

    # Sezioni consolidate v2.
    merged["router"] = _validate_router_section(raw.get("router"), merged["router"])
    merged["updater"] = _validate_updater_section(raw.get("updater"), merged["updater"])
    merged["resources"] = _validate_resources_section(raw.get("resources"), merged["resources"])
    merged["security"] = _validate_security_section(raw.get("security"), merged["security"])
    merged["voice_engine"] = _validate_voice_engine_section(raw.get("voice_engine"), merged["voice_engine"])

    # Mantiene coerente il flag internet top-level con security.internet_enabled (unica fonte di verità).
    if "security" in raw and isinstance(raw["security"], dict) and "internet_enabled" in raw["security"]:
        merged["internet"] = bool(merged["security"]["internet_enabled"])
    elif "internet" in raw and isinstance(raw["internet"], bool):
        merged["security"]["internet_enabled"] = raw["internet"]

    if "migrated_from" in raw and isinstance(raw["migrated_from"], list):
        merged["migrated_from"] = list(dict.fromkeys(str(x) for x in raw["migrated_from"] if x))

    merged["schema_version"] = APP_SETTINGS_SCHEMA_VERSION
    return merged


class AppSettingsStore:
    """Gestore thread-safe e consolidato di ``settings/app_settings.json`` (schema v2)."""

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._last_error: str | None = None
        self._corrupt_backup_path: str | None = None
        self._last_migration_backups: list[str] = []

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def backup_dir(self) -> Path | None:
        return self._path.parent / "backups" if self._path is not None else None

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def corrupt_backup_path(self) -> str | None:
        return self._corrupt_backup_path

    @property
    def last_migration_backups(self) -> list[str]:
        return list(self._last_migration_backups)

    def _backup_file(self, src: Path, label: str = "backup") -> str | None:
        if not src.is_file():
            return None
        bdir = self.backup_dir or src.parent
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        safe_label = "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in label)[:32]
        target = bdir / f"{src.stem}.{stamp}_{safe_label}{src.suffix}"
        try:
            bdir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
            return str(target)
        except OSError:
            return None

    def _backup_corrupt_file(self, src: Path) -> str | None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        target = src.with_name(f"{src.stem}.corrupt_{stamp}.json")
        try:
            shutil.copy2(src, target)
            return str(target)
        except OSError:
            return None

    def _read_json_dict(self, path: Path) -> dict[str, Any] | None:
        if not path.is_file():
            return None
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            return parsed if isinstance(parsed, dict) else None
        except (OSError, ValueError, json.JSONDecodeError):
            return None

    def _migrate_legacy_files_locked(
        self,
        current: dict[str, Any],
        *,
        existing_schema_version: Any,
    ) -> tuple[dict[str, Any], bool, list[str]]:
        """Migra non distruttivamente ``router.json``, ``voice.json`` e ``updater.json``."""
        if self._path is None:
            return current, False, []
        settings_dir = self._path.parent
        migrated_from = list(current.get("migrated_from") or [])
        backups: list[str] = []
        changed = False
        patch: dict[str, Any] = {}

        if self._path.is_file() and existing_schema_version != APP_SETTINGS_SCHEMA_VERSION:
            bak = self._backup_file(self._path, label="pre_v2_migration")
            if bak:
                backups.append(bak)
            changed = True

        # router.json -> router section
        router_path = settings_dir / "router.json"
        if "router.json" not in migrated_from and router_path.is_file():
            raw_router = self._read_json_dict(router_path)
            if raw_router is not None:
                bak = self._backup_file(router_path, label="legacy_router")
                if bak:
                    backups.append(bak)
                patch["router"] = raw_router
                migrated_from.append("router.json")
                changed = True

        # voice.json -> flat shared keys + voice_engine section (senza duplicare chiavi)
        voice_path = settings_dir / "voice.json"
        if "voice.json" not in migrated_from and voice_path.is_file():
            raw_voice = self._read_json_dict(voice_path)
            if raw_voice is not None:
                bak = self._backup_file(voice_path, label="legacy_voice")
                if bak:
                    backups.append(bak)
                voice_flat_map = {
                    "enabled": "voice",
                    "microphone": "microphone",
                    "push_to_talk": "push_to_talk",
                    "wake_word": "wake_word",
                    "language": "voice_language",
                    "mode": "voice_mode",
                    "tts_voice": "tts_voice",
                    "tts_speed": "tts_speed",
                    "tts_volume": "tts_volume",
                    "microphone_device_id": "microphone_device_id",
                    "max_audio_seconds": "voice_max_audio_seconds",
                    "vad_threshold": "vad_threshold",
                    "wake_word_threshold": "wake_word_threshold",
                    "wake_word_confirmation_frames": "wake_word_confirmation_frames",
                    "wake_word_noise_floor": "wake_word_noise_floor",
                    "follow_up_window_s": "follow_up_window_s",
                }
                for src_key, dst_key in voice_flat_map.items():
                    if src_key in raw_voice and raw_voice[src_key] is not None:
                        # Migrazione non distruttiva: se app_settings.json ha già un valore esplicito
                        # salvato dall'utente (updated_at presente), non sovrascriverlo con un legacy vecchio.
                        if (
                            self._path.is_file()
                            and current.get("updated_at") is not None
                            and current.get(dst_key) != DEFAULT_APP_SETTINGS.get(dst_key)
                        ):
                            continue
                        patch[dst_key] = raw_voice[src_key]
                engine_patch: dict[str, Any] = {}
                for k in ("stt_provider", "tts_provider", "vad_provider", "stt_model", "device"):
                    if k in raw_voice and raw_voice[k] is not None:
                        existing_engine = current.get("voice_engine") if isinstance(current.get("voice_engine"), dict) else {}
                        if (
                            self._path.is_file()
                            and current.get("updated_at") is not None
                            and existing_engine.get(k) not in (None, "", "disabled")
                            and raw_voice[k] == "disabled"
                        ):
                            continue
                        engine_patch[k] = raw_voice[k]
                if engine_patch:
                    patch["voice_engine"] = engine_patch
                migrated_from.append("voice.json")
                changed = True

        # updater.json -> updater section (lascia updater.json intatto per compatibilità Tauri)
        updater_path = settings_dir / "updater.json"
        if "updater.json" not in migrated_from and updater_path.is_file():
            raw_updater = self._read_json_dict(updater_path)
            if raw_updater is not None:
                bak = self._backup_file(updater_path, label="legacy_updater")
                if bak:
                    backups.append(bak)
                patch["updater"] = raw_updater
                migrated_from.append("updater.json")
                changed = True

        if changed:
            patch["migrated_from"] = migrated_from
            merged = validate_app_settings(patch, base=current)
            if isinstance(current.get("updated_at"), str):
                merged["updated_at"] = current["updated_at"]
            return merged, True, backups
        return current, False, backups

    def load(self) -> dict[str, Any]:
        """Carica le impostazioni salvate eseguendo eventuale migrazione v2 non distruttiva."""
        with self._lock:
            if self._path is None:
                return _clone_defaults()

            existing_schema: Any = None
            parsed: dict[str, Any] = {}
            if self._path.is_file():
                try:
                    raw_text = self._path.read_text(encoding="utf-8")
                    loaded_obj = json.loads(raw_text)
                    if not isinstance(loaded_obj, dict):
                        raise ValueError("Il file impostazioni deve contenere un oggetto JSON.")
                    parsed = loaded_obj
                    existing_schema = parsed.get("schema_version")
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    self._last_error = f"Impostazioni locali non leggibili: {exc}"
                    self._corrupt_backup_path = self._backup_corrupt_file(self._path)
                    logger.warning(
                        "File app_settings.json non valido, creato backup di sicurezza",
                        extra={"event": "app_settings_load_error"},
                    )
                    return _clone_defaults()

            self._last_error = None
            loaded = validate_app_settings(parsed, base=DEFAULT_APP_SETTINGS)
            if isinstance(parsed.get("updated_at"), str):
                loaded["updated_at"] = parsed["updated_at"]

            migrated, did_migrate, backups = self._migrate_legacy_files_locked(
                loaded, existing_schema_version=existing_schema
            )
            if backups:
                self._last_migration_backups = backups
            if did_migrate and (self._path.is_file() or migrated.get("migrated_from")):
                try:
                    self._write_atomic_locked(migrated)
                except OSError:
                    pass
            return migrated

    def _write_atomic_locked(self, data: dict[str, Any]) -> None:
        assert self._path is not None
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        tmp_path = self._path.with_name(f".{self._path.name}.{os.getpid()}.tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, self._path)

    def save(self, patch: dict[str, Any], *, replace: bool = False) -> dict[str, Any]:
        """Valida e salva atomicamente le impostazioni consolidate su disco."""
        with self._lock:
            base = _clone_defaults() if replace else self.load()
            validated = validate_app_settings(patch, base=base)
            validated["updated_at"] = _utc_now_iso()

            if self._path is None:
                self._last_error = "JARVIS_DATA_DIR non configurata: impostazioni solo in memoria."
                return validated

            try:
                self._write_atomic_locked(validated)
                self._last_error = None
            except OSError as exc:
                self._last_error = f"Impossibile salvare le impostazioni su disco: {exc}"
                logger.warning(
                    "Scrittura app_settings.json fallita",
                    extra={"event": "app_settings_save_error"},
                )
                raise RuntimeError(self._last_error) from exc
            return validated

    def sync_router_config(self, router_cfg: dict[str, Any]) -> None:
        """Sincronizza la sezione ``router`` senza sovrascrivere le altre preferenze."""
        try:
            self.save({"router": router_cfg})
        except RuntimeError:
            pass

    def sync_voice_config(self, voice_cfg: dict[str, Any]) -> None:
        """Sincronizza la configurazione vocale evitando duplicazione di chiavi."""
        patch: dict[str, Any] = {}
        flat_map = {
            "enabled": "voice",
            "microphone": "microphone",
            "push_to_talk": "push_to_talk",
            "wake_word": "wake_word",
            "language": "voice_language",
            "mode": "voice_mode",
            "tts_voice": "tts_voice",
            "tts_speed": "tts_speed",
            "tts_volume": "tts_volume",
            "microphone_device_id": "microphone_device_id",
            "max_audio_seconds": "voice_max_audio_seconds",
            "vad_threshold": "vad_threshold",
            "wake_word_threshold": "wake_word_threshold",
            "wake_word_confirmation_frames": "wake_word_confirmation_frames",
            "wake_word_noise_floor": "wake_word_noise_floor",
            "follow_up_window_s": "follow_up_window_s",
        }
        for src, dst in flat_map.items():
            if src in voice_cfg and voice_cfg[src] is not None:
                patch[dst] = voice_cfg[src]
        engine_patch: dict[str, Any] = {}
        for key in ("stt_provider", "tts_provider", "vad_provider", "stt_model", "device"):
            if key in voice_cfg and voice_cfg[key] is not None:
                engine_patch[key] = voice_cfg[key]
        if engine_patch:
            patch["voice_engine"] = engine_patch
        if patch:
            try:
                self.save(patch)
            except RuntimeError:
                pass
