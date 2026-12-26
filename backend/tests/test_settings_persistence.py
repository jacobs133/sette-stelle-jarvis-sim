"""Test stdlib per la persistenza centralizzata di AppSettingsStore."""

from __future__ import annotations

import json
from pathlib import Path

from app.settings_store import APP_SETTINGS_SCHEMA_VERSION, AppSettingsStore


def test_settings_save_reload_and_partial_update(tmp_path: Path) -> None:
    path = tmp_path / "settings" / "app_settings.json"
    store = AppSettingsStore(path)

    # Default puliti quando il file non esiste ancora.
    initial = store.load()
    assert initial["schema_version"] == APP_SETTINGS_SCHEMA_VERSION
    assert initial["tts_voice"] == "it_IT-paola-medium"
    assert store.last_error is None

    # Salvataggio completo e ricarica da una nuova istanza (simula riavvio app).
    saved = store.save(
        {
            "theme": "light",
            "temperature": 0.9,
            "context": 32768,
            "tts_voice": "it_IT-riccardo-x_low",
            "tts_speed": 1.25,
            "tts_volume": 0.75,
            "microphone_device_id": "mic-usb-01",
            "voice_max_audio_seconds": 60,
            "vad_threshold": 0.35,
            "voice_language": "en",
            "chat_history_window": 0,
            "chat_show_memory_hint": False,
        }
    )
    assert path.is_file()
    assert saved["updated_at"] is not None

    reloaded = AppSettingsStore(path).load()
    assert reloaded["theme"] == "light"
    assert reloaded["temperature"] == 0.9
    assert reloaded["context"] == 32768
    assert reloaded["tts_voice"] == "it_IT-riccardo-x_low"
    assert reloaded["tts_speed"] == 1.25
    assert reloaded["tts_volume"] == 0.75
    assert reloaded["microphone_device_id"] == "mic-usb-01"
    assert reloaded["voice_max_audio_seconds"] == 60
    assert reloaded["vad_threshold"] == 0.35
    assert reloaded["voice_language"] == "en"
    assert reloaded["chat_history_window"] == 0
    assert reloaded["chat_show_memory_hint"] is False

    # Aggiornamento parziale non deve resettare le chiavi salvate in precedenza.
    store.save({"temperature": 0.2})
    after_partial = AppSettingsStore(path).load()
    assert after_partial["temperature"] == 0.2
    assert after_partial["tts_voice"] == "it_IT-riccardo-x_low"
    assert after_partial["context"] == 32768


def test_settings_clamping_migration_and_corrupt_backup(tmp_path: Path) -> None:
    path = tmp_path / "settings" / "app_settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)

    # Migrazione non distruttiva da schema precedente (manca schema_version e chiavi nuove).
    path.write_text(json.dumps({"theme": "light", "model": "qwen2.5:14b"}), encoding="utf-8")
    store = AppSettingsStore(path)
    migrated = store.load()
    assert migrated["theme"] == "light"
    assert migrated["model"] == "qwen2.5:14b"
    assert migrated["schema_version"] == APP_SETTINGS_SCHEMA_VERSION
    assert migrated["tts_speed"] == 1.0

    # Clamping di valori fuori range.
    clamped = store.save(
        {
            "temperature": 99.0,
            "tts_speed": 0.1,
            "tts_volume": 5.0,
            "vad_threshold": -1.0,
            "voice_max_audio_seconds": 9999,
            "context": 10,
        }
    )
    assert clamped["temperature"] == 2.0
    assert clamped["tts_speed"] == 0.6
    assert clamped["tts_volume"] == 1.0
    assert clamped["vad_threshold"] == 0.05
    assert clamped["voice_max_audio_seconds"] == 300
    assert clamped["context"] == 512

    # File corrotto: deve creare backup di sicurezza senza perdere l'originale.
    path.write_text("{json corrotto!!!", encoding="utf-8")
    corrupt_store = AppSettingsStore(path)
    recovered = corrupt_store.load()
    assert recovered["schema_version"] == APP_SETTINGS_SCHEMA_VERSION
    assert corrupt_store.last_error is not None
    assert corrupt_store.corrupt_backup_path is not None
    backup_file = Path(corrupt_store.corrupt_backup_path)
    assert backup_file.is_file()
    assert backup_file.read_text(encoding="utf-8") == "{json corrotto!!!"
