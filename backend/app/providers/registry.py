"""Registro dei provider locali: seleziona l'implementazione dalla configurazione."""

from __future__ import annotations

from app.config import Settings
from app.providers.base import ModelProvider
from app.providers.ollama import OllamaProvider


def create_model_provider(settings: Settings) -> ModelProvider:
    """Crea l'istanza del provider configurato.

    Per aggiungere un nuovo runtime (es. llama.cpp), registrarlo qui senza
    modificare il servizio conversazionale o le route HTTP.
    """
    if settings.model_provider == "ollama":
        return OllamaProvider(
            base_url=settings.ollama_url,
            default_model=settings.ollama_model,
            health_timeout_seconds=settings.ollama_health_timeout_seconds,
            chat_timeout_seconds=settings.ollama_chat_timeout_seconds,
        )
    raise ValueError(f"Provider non supportato: {settings.model_provider}")
