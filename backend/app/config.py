"""Configurazione centralizzata del backend JARVIS.

Tutte le impostazioni sono lette da variabili d'ambiente con prefisso ``JARVIS_``
(o da ``backend/.env`` locale, escluso da Git). In Fase 1 il backend rifiuta
l'avvio su indirizzi diversi da loopback (``127.0.0.1``, ``localhost``, ``::1``)
e non accetta mai URL di Ollama provenienti dal frontend.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ALLOWED_VOICE_SAMPLE_RATES = frozenset({8000, 16000, 22050, 24000, 44100, 48000})
_VOICE_PROVIDER_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_VOICE_LANGUAGE_PATTERN = re.compile(r"^[a-z]{2,3}(-[a-z]{2,4})?$")

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

DEFAULT_CORS_ORIGINS = (
    "http://localhost:3000,"
    "http://127.0.0.1:3000,"
    "http://localhost:8080,"
    "http://127.0.0.1:8080"
)


class Settings(BaseSettings):
    """Impostazioni validate del servizio backend."""

    model_config = SettingsConfigDict(
        env_prefix="JARVIS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "JARVIS Backend"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: str = DEFAULT_CORS_ORIGINS
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # Cartella dati persistente (es. %LOCALAPPDATA%\JARVIS su Windows desktop).
    data_dir: str | None = None

    model_provider: Literal["ollama"] = "ollama"
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = Field(default="llama3.1:8b", min_length=1, max_length=120)
    ollama_health_timeout_seconds: float = Field(default=2.5, gt=0.1, le=30.0)
    ollama_chat_timeout_seconds: float = Field(default=120.0, gt=1.0, le=600.0)
    allow_model_override: bool = False

    max_history_messages: int = Field(default=0, ge=0, le=5000)
    max_message_chars: int = Field(default=0, ge=0, le=5_000_000)
    max_total_context_chars: int = Field(default=0, ge=0, le=10_000_000)
    # Budget predefinito della finestra attiva inviata al modello locale (quando num_ctx non è specificato).
    # Il messaggio completo viene comunque archiviato integralmente su disco.
    model_context_window_chars: int = Field(default=24_000, ge=2_000, le=512_000)

    # Infrastruttura vocale (V2): disattivata per impostazione predefinita.
    # Dispositivo predefinito CPU per non contendere VRAM a qwen3.5:27b su RTX 4090.
    voice_enabled: bool = False
    voice_stt_provider: str = Field(default="disabled", min_length=1, max_length=64)
    voice_tts_provider: str = Field(default="disabled", min_length=1, max_length=64)
    voice_vad_provider: str = Field(default="disabled", min_length=1, max_length=64)
    voice_mode: Literal["push_to_talk", "wake_word", "continuous"] = "push_to_talk"
    voice_language: str = Field(default="it", min_length=2, max_length=16)
    voice_device: Literal["cpu", "cuda", "auto"] = "cpu"
    voice_max_session_seconds: int = Field(default=300, ge=10, le=3600)
    voice_max_audio_seconds: int = Field(default=30, ge=1, le=300)
    voice_sample_rate: int = Field(default=16000)
    voice_channels: int = Field(default=1, ge=1, le=2)

    # Configurazione V3 (modelli locali in %LOCALAPPDATA%\JARVIS\voice_models).
    voice_stt_model: str = Field(default="small", min_length=1, max_length=160)
    voice_stt_compute_type: Literal["int8", "int8_float16", "float16", "float32"] = "int8"
    voice_stt_cpu_threads: int = Field(default=0, ge=0, le=64)
    voice_tts_voice: str = Field(default="it_IT-paola-medium", min_length=1, max_length=120)
    voice_tts_speed: float = Field(default=1.0, ge=0.6, le=1.6)
    voice_tts_volume: float = Field(default=1.0, ge=0.0, le=1.0)
    voice_microphone_device_id: str = Field(default="", max_length=256)
    voice_tts_models_dir: str | None = None
    voice_stt_models_dir: str | None = None
    voice_vad_model_path: str | None = None
    voice_vad_threshold: float = Field(default=0.5, ge=0.05, le=0.95)
    voice_piper_bin: str | None = None
    voice_offline_only: bool = True

    # Configurazione V4 (Memoria Personale Avanzata locale in %LOCALAPPDATA%\JARVIS).
    memory_enabled: bool = True
    memory_embedding_model: str = Field(default="", max_length=120)

    # Configurazione V3.0 (Intelligent Model Router locale).
    router_enabled: bool = True
    router_default_mode: Literal["auto", "speed", "quality", "manual"] = "auto"
    router_discovery_ttl_seconds: float = Field(default=15.0, ge=1.0, le=300.0)
    router_hardware_ttl_seconds: float = Field(default=3.0, ge=0.5, le=60.0)

    # Configurazione V4.0 F1 (Autenticazione loopback per-sessione e SSE).
    runtime_mode: Literal["release", "dev", "test"] = "dev"
    auth_mode: Literal["required", "disabled_for_tests"] = "required"
    session_token: str | None = Field(default=None, repr=False)
    instance_id: str | None = Field(default=None, max_length=128)
    sse_heartbeat_seconds: float = Field(default=15.0, ge=1.0, le=120.0)

    @field_validator("host")
    @classmethod
    def validate_loopback_host(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in LOOPBACK_HOSTS:
            raise ValueError(
                "In Fase 1 il backend deve ascoltare solo su loopback "
                "(127.0.0.1, localhost o ::1)."
            )
        return normalized

    @field_validator("ollama_url")
    @classmethod
    def validate_ollama_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        parsed = urlparse(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("JARVIS_OLLAMA_URL deve essere un URL HTTP o HTTPS valido.")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError(
                "JARVIS_OLLAMA_URL non deve contenere credenziali, query string o frammenti."
            )
        return cleaned

    @field_validator("ollama_model")
    @classmethod
    def validate_ollama_model(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or any(ch.isspace() for ch in cleaned):
            raise ValueError("JARVIS_OLLAMA_MODEL non valido.")
        return cleaned

    @field_validator("cors_origins")
    @classmethod
    def validate_cors_origins(cls, value: str) -> str:
        origins = [item.strip() for item in value.split(",") if item.strip()]
        if not origins:
            raise ValueError("JARVIS_CORS_ORIGINS deve includere almeno un'origine valida.")
        for origin in origins:
            if origin == "*":
                raise ValueError("CORS wildcard ('*') non consentito.")
            parsed = urlparse(origin)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError(f"Origine CORS non valida: {origin}")
            if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
                raise ValueError(f"Origine CORS non valida (deve essere solo schema+host+porta): {origin}")
        return ",".join(origin.rstrip("/") for origin in origins)

    @field_validator("voice_stt_provider", "voice_tts_provider", "voice_vad_provider")
    @classmethod
    def validate_voice_provider_name(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not _VOICE_PROVIDER_PATTERN.fullmatch(cleaned):
            raise ValueError(
                "I nomi provider vocali accettano solo lettere minuscole, numeri, '-' e '_'."
            )
        return cleaned

    @field_validator("voice_language")
    @classmethod
    def validate_voice_language(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not _VOICE_LANGUAGE_PATTERN.fullmatch(cleaned):
            raise ValueError(
                "JARVIS_VOICE_LANGUAGE deve essere un codice lingua valido (es. 'it')."
            )
        return cleaned

    @field_validator("voice_sample_rate")
    @classmethod
    def validate_voice_sample_rate(cls, value: int) -> int:
        if value not in ALLOWED_VOICE_SAMPLE_RATES:
            allowed = ", ".join(str(rate) for rate in sorted(ALLOWED_VOICE_SAMPLE_RATES))
            raise ValueError(f"JARVIS_VOICE_SAMPLE_RATE non valido. Valori ammessi: {allowed}.")
        return value

    @model_validator(mode="after")
    def validate_voice_durations(self) -> Settings:
        if self.voice_max_audio_seconds > self.voice_max_session_seconds:
            raise ValueError(
                "JARVIS_VOICE_MAX_AUDIO_SECONDS non può superare JARVIS_VOICE_MAX_SESSION_SECONDS."
            )
        if self.runtime_mode == "release" and self.auth_mode != "required":
            raise ValueError(
                "JARVIS_AUTH_MODE=disabled_for_tests non è consentito in modalità release."
            )
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    def ensure_data_dirs(self) -> Path | None:
        """Crea le sottocartelle persistenti locali se ``JARVIS_DATA_DIR`` è impostata."""
        if not self.data_dir or not self.data_dir.strip():
            return None
        base = Path(self.data_dir.strip()).expanduser()
        base.mkdir(parents=True, exist_ok=True)
        for subdir in (
            "memory",
            "memory/backups",
            "memory/embeddings",
            "settings",
            "database",
            "database/backups",
            "voice_models",
            "voice_models/whisper",
            "voice_models/piper",
            "voice_models/vad",
            "logs",
        ):
            (base / subdir).mkdir(parents=True, exist_ok=True)
        return base

    def resolve_data_dir(self) -> Path | None:
        if not self.data_dir or not self.data_dir.strip():
            return None
        return Path(self.data_dir.strip()).expanduser()

    def resolve_whisper_models_dir(self) -> Path | None:
        if self.voice_stt_models_dir and self.voice_stt_models_dir.strip():
            return Path(self.voice_stt_models_dir.strip()).expanduser()
        data_dir = self.resolve_data_dir()
        return data_dir / "voice_models" / "whisper" if data_dir is not None else None

    def resolve_piper_models_dir(self) -> Path | None:
        if self.voice_tts_models_dir and self.voice_tts_models_dir.strip():
            return Path(self.voice_tts_models_dir.strip()).expanduser()
        data_dir = self.resolve_data_dir()
        return data_dir / "voice_models" / "piper" if data_dir is not None else None

    def resolve_vad_model_path(self) -> Path | None:
        if self.voice_vad_model_path and self.voice_vad_model_path.strip():
            return Path(self.voice_vad_model_path.strip()).expanduser()
        data_dir = self.resolve_data_dir()
        return data_dir / "voice_models" / "vad" / "silero_vad.onnx" if data_dir is not None else None

    def resolve_voice_config_path(self) -> Path | None:
        data_dir = self.resolve_data_dir()
        return data_dir / "settings" / "voice.json" if data_dir is not None else None

    def resolve_router_config_path(self) -> Path | None:
        data_dir = self.resolve_data_dir()
        return data_dir / "settings" / "router.json" if data_dir is not None else None

    def resolve_app_settings_path(self) -> Path | None:
        data_dir = self.resolve_data_dir()
        return data_dir / "settings" / "app_settings.json" if data_dir is not None else None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Restituisce l'istanza condivisa di configurazione."""
    return Settings()
