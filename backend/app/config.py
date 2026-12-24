"""Configurazione centralizzata del backend JARVIS.

Tutte le impostazioni sono lette da variabili d'ambiente con prefisso ``JARVIS_``
(o da ``backend/.env`` locale, escluso da Git). In Fase 1 il backend rifiuta
l'avvio su indirizzi diversi da loopback (``127.0.0.1``, ``localhost``, ``::1``)
e non accetta mai URL di Ollama provenienti dal frontend.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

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

    model_provider: Literal["ollama"] = "ollama"
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = Field(default="llama3.1:8b", min_length=1, max_length=120)
    ollama_health_timeout_seconds: float = Field(default=2.5, gt=0.1, le=30.0)
    ollama_chat_timeout_seconds: float = Field(default=120.0, gt=1.0, le=600.0)
    allow_model_override: bool = False

    max_history_messages: int = Field(default=30, ge=0, le=100)
    max_message_chars: int = Field(default=10_000, ge=100, le=50_000)
    max_total_context_chars: int = Field(default=40_000, ge=1_000, le=200_000)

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

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Restituisce l'istanza condivisa di configurazione."""
    return Settings()
