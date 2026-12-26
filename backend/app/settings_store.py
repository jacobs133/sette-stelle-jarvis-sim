"""Archivio persistente centralizzato e atomico per le impostazioni di JARVIS.

Salva le impostazioni applicative generali, AI, chat, privacy, sicurezza e preferenze
vocali client in ``<JARVIS_DATA_DIR>/settings/app_settings.json`` (su Windows:
``%LOCALAPPDATA%\\JARVIS\\settings\\app_settings.json``).

Caratteristiche:
- Schema versionato con migrazione non distruttiva.
- Scrittura atomica (file temporaneo + fsync + replace) protetta da lock.
- Backup automatico di eventuali file corrotti prima del ripristino parziale.
- Validazione e clamping espliciti senza sovrascrivere chiavi già salvate.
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

APP_SETTINGS_SCHEMA_VERSION = 1

_ALLOWED_THEMES = frozenset({"dark", "light", "system"})
_ALLOWED_STARTUPS = frozenset({"home", "chat", "memory"})
_ALLOWED_ADAPTERS = frozenset({"http", "mock"})
_ALLOWED_VOICE_MODES = frozenset({"push_to_talk", "continuous"})
_ALLOWED_LOG_LEVELS = frozenset({"off", "errors", "metadata"})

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
    "wake_word": False,
    "voice_language": "it",
    "voice_mode": "push_to_talk",
    "tts_voice": "it_IT-paola-medium",
    "tts_speed": 1.0,
    "tts_volume": 1.0,
    "microphone_device_id": "",
    "voice_max_audio_seconds": 30,
    "vad_threshold": 0.5,
    "chat_show_memory_hint": True,
    "chat_history_window": 0,  # 0 = invia tutta la cronologia disponibile (con budgeting backend)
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


def validate_app_settings(raw: dict[str, Any], *, base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Unisce in modo sicuro ``raw`` sopra ``base`` (o i default) validando ogni campo."""
    merged: dict[str, Any] = dict(DEFAULT_APP_SETTINGS)
    if base:
        merged.update(base)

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
    if "voice_max_audio_seconds" in raw:
        merged["voice_max_audio_seconds"] = _clamp_int(
            raw["voice_max_audio_seconds"], 5, 300, int(merged["voice_max_audio_seconds"])
        )
    if "chat_history_window" in raw:
        merged["chat_history_window"] = _clamp_int(
            raw["chat_history_window"], 0, 2000, int(merged["chat_history_window"])
        )

    merged["schema_version"] = APP_SETTINGS_SCHEMA_VERSION
    return merged


class AppSettingsStore:
    """Gestore thread-safe del file ``settings/app_settings.json``."""

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._last_error: str | None = None
        self._corrupt_backup_path: str | None = None

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def corrupt_backup_path(self) -> str | None:
        return self._corrupt_backup_path

    def _backup_corrupt_file(self, src: Path) -> str | None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        target = src.with_name(f"{src.stem}.corrupt_{stamp}.json")
        try:
            shutil.copy2(src, target)
            return str(target)
        except OSError:
            return None

    def load(self) -> dict[str, Any]:
        """Carica le impostazioni salvate unendo solo i campi mancanti (non distruttivo)."""
        with self._lock:
            if self._path is None:
                return dict(DEFAULT_APP_SETTINGS)
            if not self._path.is_file():
                return dict(DEFAULT_APP_SETTINGS)
            try:
                raw_text = self._path.read_text(encoding="utf-8")
                parsed = json.loads(raw_text)
                if not isinstance(parsed, dict):
                    raise ValueError("Il file impostazioni deve contenere un oggetto JSON.")
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self._last_error = f"Impostazioni locali non leggibili: {exc}"
                self._corrupt_backup_path = self._backup_corrupt_file(self._path)
                logger.warning(
                    "File app_settings.json non valido, creato backup di sicurezza",
                    extra={"event": "app_settings_load_error"},
                )
                return dict(DEFAULT_APP_SETTINGS)

            self._last_error = None
            loaded = validate_app_settings(parsed, base=DEFAULT_APP_SETTINGS)
            if isinstance(parsed.get("updated_at"), str):
                loaded["updated_at"] = parsed["updated_at"]
            # Migrazione non distruttiva se lo schema su disco è precedente o mancava qualche chiave.
            old_version = parsed.get("schema_version")
            if old_version != APP_SETTINGS_SCHEMA_VERSION:
                try:
                    self._write_atomic_locked(loaded)
                except OSError:
                    pass
            return loaded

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
        """Valida e salva atomicamente le impostazioni su disco."""
        with self._lock:
            base = DEFAULT_APP_SETTINGS if replace else self.load()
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
