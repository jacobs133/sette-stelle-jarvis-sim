"""Test completi di persistenza, migrazione e ripristino della configurazione vocale (JARVIS v0.5.2)."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

# Stub minimi stdlib-only se pydantic/pydantic_settings non sono installati nel container di test.
try:
    import pydantic  # noqa: F401
    import pydantic_settings  # noqa: F401
except ModuleNotFoundError:
    pydantic_mod = types.ModuleType("pydantic")

    class _BaseModel:
        def __init__(self, **kwargs):
            for cls in reversed(type(self).__mro__):
                for name, val in vars(cls).items():
                    if not name.startswith("_") and not callable(val) and name != "model_config":
                        if not hasattr(self, name):
                            setattr(self, name, val)
            for k, v in kwargs.items():
                setattr(self, k, v)

        def model_copy(self, update=None):
            data = dict(self.__dict__)
            if update:
                data.update(update)
            return type(self)(**data)

        def model_dump(self):
            return dict(self.__dict__)

    pydantic_mod.BaseModel = _BaseModel
    pydantic_mod.ConfigDict = lambda **kwargs: dict(kwargs)
    pydantic_mod.Field = lambda default=None, **kwargs: default
    pydantic_mod.field_validator = lambda *args, **kwargs: (lambda fn: fn)
    pydantic_mod.model_validator = lambda *args, **kwargs: (lambda fn: fn)
    sys.modules["pydantic"] = pydantic_mod

    pydantic_settings_mod = types.ModuleType("pydantic_settings")
    pydantic_settings_mod.BaseSettings = _BaseModel
    pydantic_settings_mod.SettingsConfigDict = lambda **kwargs: dict(kwargs)
    sys.modules["pydantic_settings"] = pydantic_settings_mod

try:
    import fastapi  # noqa: F401
except ModuleNotFoundError:
    fastapi_mod = types.ModuleType("fastapi")
    status_mod = types.SimpleNamespace(
        HTTP_400_BAD_REQUEST=400,
        HTTP_404_NOT_FOUND=404,
        HTTP_500_INTERNAL_SERVER_ERROR=500,
        HTTP_501_NOT_IMPLEMENTED=501,
        HTTP_502_BAD_GATEWAY=502,
        HTTP_503_SERVICE_UNAVAILABLE=503,
        HTTP_504_GATEWAY_TIMEOUT=504,
    )
    fastapi_mod.status = status_mod
    sys.modules["fastapi"] = fastapi_mod

try:
    import httpx  # noqa: F401
except ModuleNotFoundError:
    httpx_mod = types.ModuleType("httpx")
    httpx_mod.Timeout = lambda *args, **kwargs: None
    httpx_mod.AsyncClient = object
    httpx_mod.HTTPError = Exception
    sys.modules["httpx"] = httpx_mod

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.config import Settings
from app.settings_store import AppSettingsStore
from app.voice.providers.installer import load_persisted_voice_config, save_persisted_voice_config
from app.voice.providers.piper_tts import PiperTtsProvider
from app.voice.providers.turn_manager import VoiceTurnManager
from app.voice.schemas import VoiceConfigUpdateRequest
from app.voice.service import VoiceService, resolve_startup_voice_settings


def _make_settings(data_dir: Path, **overrides) -> Settings:
    base = {
        "data_dir": str(data_dir),
        "voice_enabled": False,
        "voice_stt_provider": "disabled",
        "voice_tts_provider": "disabled",
        "voice_vad_provider": "disabled",
        "voice_stt_model": "small",
        "voice_tts_voice": "it_IT-paola-medium",
        "voice_tts_speed": 1.0,
        "voice_tts_volume": 1.0,
        "voice_language": "it",
        "voice_device": "cpu",
        "voice_mode": "push_to_talk",
        "voice_vad_threshold": 0.5,
        "voice_max_audio_seconds": 30,
        "voice_microphone_device_id": "",
        "voice_offline_only": True,
        "voice_piper_bin": None,
        "voice_stt_compute_type": "int8",
        "voice_stt_cpu_threads": 0,
        "voice_tts_models_dir": None,
        "voice_stt_models_dir": None,
        "voice_vad_model_path": None,
        "voice_sample_rate": 16000,
        "voice_channels": 1,
        "voice_max_session_seconds": 300,
    }
    base.update(overrides)
    return Settings(**base)


class TestVoiceSettingsPersistenceV052(unittest.TestCase):
    def test_riccardo_microphone_and_dual_ptt_wakeword_survive_multiple_restarts(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                data_dir = Path(tmp)
                app_path = data_dir / "settings" / "app_settings.json"
                store = AppSettingsStore(app_path)

                # Avvio iniziale e configurazione completa utente (Riccardo + microfono USB + PTT + Wake Word).
                initial_settings = _make_settings(data_dir)
                vs = VoiceService(
                    settings=initial_settings,
                    on_config_saved=store.sync_voice_config,
                )
                await vs.update_config(
                    VoiceConfigUpdateRequest(
                        enabled=True,
                        tts_voice="it_IT-riccardo-x_low",
                        tts_speed=1.15,
                        tts_volume=0.85,
                        microphone_device_id="usb-mic-studio-01",
                        mode="push_to_talk",
                        stt_model="medium",
                        device="cpu",
                    )
                )
                store.save(
                    {
                        "voice": True,
                        "microphone": True,
                        "push_to_talk": True,
                        "wake_word": True,
                        "wake_word_threshold": 0.45,
                        "wake_word_confirmation_frames": 3,
                        "follow_up_window_s": 25.0,
                    }
                )
                await vs.aclose()

                # Simula 3 riavvii completi consecutivi senza riscrivere nulla.
                for _restart in range(3):
                    reloaded_store = AppSettingsStore(app_path)
                    values = reloaded_store.load()
                    restored_settings = resolve_startup_voice_settings(
                        _make_settings(data_dir),
                        values,
                        app_settings_path=reloaded_store.path,
                    )
                    restarted_vs = VoiceService(
                        settings=restored_settings,
                        on_config_saved=reloaded_store.sync_voice_config,
                    )
                    cfg = restarted_vs.get_config()
                    self.assertTrue(cfg.enabled)
                    self.assertEqual(cfg.tts_voice, "it_IT-riccardo-x_low")
                    self.assertEqual(cfg.tts_speed, 1.15)
                    self.assertEqual(cfg.tts_volume, 0.85)
                    self.assertEqual(cfg.microphone_device_id, "usb-mic-studio-01")
                    self.assertEqual(cfg.mode, "push_to_talk")
                    self.assertEqual(cfg.stt_model, "medium")
                    self.assertEqual(cfg.tts_provider, "piper")
                    self.assertEqual(cfg.stt_provider, "faster_whisper")
                    self.assertEqual(cfg.vad_provider, "silero_vad")
                    if isinstance(restarted_vs.tts, PiperTtsProvider):
                        self.assertEqual(restarted_vs.tts.default_voice, "it_IT-riccardo-x_low")

                    tm = VoiceTurnManager(
                        mode=restored_settings.voice_mode,
                        voice_enabled=restored_settings.voice_enabled,
                        mic_enabled=bool(values.get("microphone", True)),
                        push_to_talk_enabled=bool(values.get("push_to_talk", True)),
                        wake_word_enabled=bool(values.get("wake_word", False)),
                        follow_up_window_s=float(values.get("follow_up_window_s", 18.0)),
                    )
                    snap = tm.snapshot()
                    self.assertTrue(snap["voice_enabled"])
                    self.assertTrue(snap["mic_enabled"])
                    self.assertTrue(snap["push_to_talk_enabled"])
                    self.assertTrue(snap["wake_word_enabled"])
                    self.assertTrue(snap["ptt_always_available"])
                    self.assertEqual(snap["state"], "wake_listening")
                    await restarted_vs.aclose()

        asyncio.run(_run())

    def test_stale_voice_json_never_overrides_newer_app_settings_or_drops_real_providers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            voice_path = data_dir / "settings" / "voice.json"
            app_path = data_dir / "settings" / "app_settings.json"

            # Vecchio voice.json v0.5.1 con paola ma provider reali attivi.
            save_persisted_voice_config(
                voice_path,
                {
                    "enabled": True,
                    "stt_provider": "faster_whisper",
                    "tts_provider": "piper",
                    "vad_provider": "silero_vad",
                    "tts_voice": "it_IT-paola-medium",
                    "microphone_device_id": "",
                    "mode": "push_to_talk",
                    "updated_at": "2025-01-01T10:00:00+00:00",
                },
            )
            # app_settings.json più recente: utente ha scelto Riccardo e microfono USB,
            # ma voice_engine contiene ancora i default 'disabled'.
            store = AppSettingsStore(app_path)
            saved = store.save(
                {
                    "voice": True,
                    "tts_voice": "it_IT-riccardo-x_low",
                    "microphone_device_id": "mic-razer-seiren",
                    "voice_mode": "wake_word",
                    "wake_word": True,
                    "push_to_talk": True,
                }
            )
            # Marca app_settings.json come già migrato da voice.json per simulare un aggiornamento reale.
            saved["migrated_from"] = ["voice.json"]
            app_path.write_text(json.dumps(saved, indent=2), encoding="utf-8")

            reloaded = AppSettingsStore(app_path).load()
            resolved = resolve_startup_voice_settings(
                _make_settings(data_dir),
                reloaded,
                app_settings_path=app_path,
            )
            self.assertEqual(resolved.voice_tts_voice, "it_IT-riccardo-x_low")
            self.assertEqual(resolved.voice_microphone_device_id, "mic-razer-seiren")
            self.assertEqual(resolved.voice_mode, "wake_word")
            self.assertTrue(resolved.voice_enabled)
            # Provider reali preservati dal voice.json precedente!
            self.assertEqual(resolved.voice_stt_provider, "faster_whisper")
            self.assertEqual(resolved.voice_tts_provider, "piper")
            self.assertEqual(resolved.voice_vad_provider, "silero_vad")

    def test_legacy_migration_is_non_destructive_and_preserves_explicit_app_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            settings_dir = data_dir / "settings"
            settings_dir.mkdir(parents=True, exist_ok=True)
            voice_path = settings_dir / "voice.json"
            app_path = settings_dir / "app_settings.json"

            voice_path.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "tts_voice": "it_IT-paola-medium",
                        "microphone_device_id": "old-mic",
                        "tts_speed": 1.3,
                        "stt_provider": "faster_whisper",
                        "tts_provider": "piper",
                        "vad_provider": "silero_vad",
                    }
                ),
                encoding="utf-8",
            )
            # app_settings.json esistente con Riccardo esplicito e speed ancora default (1.0).
            app_path.write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "tts_voice": "it_IT-riccardo-x_low",
                        "microphone_device_id": "new-usb-mic",
                        "updated_at": "2026-06-01T12:00:00+00:00",
                    }
                ),
                encoding="utf-8",
            )

            loaded = AppSettingsStore(app_path).load()
            self.assertEqual(loaded["tts_voice"], "it_IT-riccardo-x_low")
            self.assertEqual(loaded["microphone_device_id"], "new-usb-mic")
            # Valore non personalizzato (speed) e provider reali vengono migrati senza distruzione.
            self.assertEqual(loaded["tts_speed"], 1.3)
            self.assertEqual(loaded["voice_engine"]["tts_provider"], "piper")
            self.assertIn("voice.json", loaded["migrated_from"])

    def test_sync_from_app_settings_rebuilds_voice_service_and_keeps_voice_json_synced(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                data_dir = Path(tmp)
                store = AppSettingsStore(data_dir / "settings" / "app_settings.json")
                vs = VoiceService(
                    settings=_make_settings(
                        data_dir,
                        voice_enabled=True,
                        voice_stt_provider="faster_whisper",
                        voice_tts_provider="piper",
                        voice_vad_provider="silero_vad",
                    ),
                    on_config_saved=store.sync_voice_config,
                )
                patch_payload = {
                    "tts_voice": "it_IT-riccardo-x_low",
                    "microphone_device_id": "headset-mic-2",
                    "push_to_talk": True,
                    "wake_word": True,
                }
                saved = store.save(patch_payload)
                await vs.sync_from_app_settings(saved, patch_payload)

                self.assertEqual(vs.get_config().tts_voice, "it_IT-riccardo-x_low")
                self.assertEqual(vs.get_config().microphone_device_id, "headset-mic-2")
                if isinstance(vs.tts, PiperTtsProvider):
                    self.assertEqual(vs.tts.default_voice, "it_IT-riccardo-x_low")

                persisted_voice = load_persisted_voice_config(data_dir / "settings" / "voice.json")
                self.assertEqual(persisted_voice["tts_voice"], "it_IT-riccardo-x_low")
                self.assertEqual(persisted_voice["microphone_device_id"], "headset-mic-2")
                self.assertTrue(persisted_voice["push_to_talk"])
                self.assertTrue(persisted_voice["wake_word"])
                self.assertIn("updated_at", persisted_voice)
                await vs.aclose()

        asyncio.run(_run())

    def test_kill_switch_mute_does_not_erase_persisted_wake_word_preference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            store = AppSettingsStore(data_dir / "settings" / "app_settings.json")
            store.save({"wake_word": True, "push_to_talk": True, "tts_voice": "it_IT-riccardo-x_low"})

            tm = VoiceTurnManager(
                mode="push_to_talk",
                voice_enabled=True,
                mic_enabled=True,
                push_to_talk_enabled=True,
                wake_word_enabled=True,
            )
            muted = tm.mute_emergency("kill_switch")
            self.assertEqual(muted["state"], "muted")
            self.assertFalse(muted["wake_word_enabled"])

            # Dopo il riavvio le preferenze su disco devono essere intatte.
            reloaded = AppSettingsStore(data_dir / "settings" / "app_settings.json").load()
            self.assertTrue(reloaded["wake_word"])
            self.assertTrue(reloaded["push_to_talk"])
            self.assertEqual(reloaded["tts_voice"], "it_IT-riccardo-x_low")

    def test_update_config_preserves_existing_extra_keys_in_voice_json(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                data_dir = Path(tmp)
                voice_path = data_dir / "settings" / "voice.json"
                save_persisted_voice_config(
                    voice_path,
                    {
                        "enabled": True,
                        "wake_word": True,
                        "push_to_talk": True,
                        "microphone": True,
                        "tts_voice": "it_IT-paola-medium",
                    },
                )
                vs = VoiceService(settings=_make_settings(data_dir, voice_enabled=True))
                await vs.update_config(VoiceConfigUpdateRequest(tts_voice="it_IT-riccardo-x_low"))
                persisted = load_persisted_voice_config(voice_path)
                self.assertEqual(persisted["tts_voice"], "it_IT-riccardo-x_low")
                self.assertTrue(persisted["wake_word"])
                self.assertTrue(persisted["push_to_talk"])
                self.assertTrue(persisted["microphone"])
                self.assertIn("updated_at", persisted)
                await vs.aclose()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
