"""Eccezioni di dominio e traduzione uniforme in risposte HTTP JSON."""

from __future__ import annotations

from fastapi import status


class JarvisError(Exception):
    """Errore applicativo gestito con codice stabile e messaggio leggibile."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


class InvalidRequestError(JarvisError):
    """Input non valido o non consentito dalla configurazione."""

    def __init__(self, message: str, *, code: str = "invalid_request") -> None:
        super().__init__(message, code=code, status_code=status.HTTP_400_BAD_REQUEST)


class ProviderUnavailableError(JarvisError):
    """Il runtime locale (es. Ollama) non è raggiungibile."""

    def __init__(
        self,
        message: str = "Il servizio AI locale non è raggiungibile.",
        *,
        code: str = "ollama_unreachable",
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


class ModelNotFoundError(JarvisError):
    """Il runtime risponde ma il modello richiesto non è installato."""

    def __init__(
        self,
        message: str = "Il modello richiesto non è installato nel runtime locale.",
        *,
        code: str = "model_missing",
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_404_NOT_FOUND)


class ProviderTimeoutError(JarvisError):
    """La generazione o la verifica del provider ha superato il timeout."""

    def __init__(
        self,
        message: str = "Il modello locale ha impiegato troppo tempo a rispondere.",
        *,
        code: str = "provider_timeout",
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_504_GATEWAY_TIMEOUT)


class ProviderResponseError(JarvisError):
    """Il provider ha restituito un errore o un payload inatteso."""

    def __init__(
        self,
        message: str = "Risposta non valida dal provider AI locale.",
        *,
        code: str = "provider_error",
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_502_BAD_GATEWAY)


class FeatureNotImplementedError(JarvisError):
    """Funzionalità prevista architetturalmente ma non ancora attiva in Fase 1."""

    def __init__(
        self,
        message: str = "Funzionalità non ancora attiva in questa versione.",
        *,
        code: str = "not_implemented",
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_501_NOT_IMPLEMENTED)


class VoiceProviderNotFoundError(JarvisError):
    """Il provider vocale richiesto non è registrato nel VoiceRegistry."""

    def __init__(
        self,
        message: str = "Il provider vocale configurato non è disponibile.",
        *,
        code: str = "voice_provider_missing",
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


class VoiceComponentUnavailableError(JarvisError):
    """Un componente vocale richiesto non è disponibile o non è inizializzato."""

    def __init__(
        self,
        message: str = "Il componente vocale richiesto non è disponibile.",
        *,
        code: str = "voice_component_unavailable",
    ) -> None:
        super().__init__(message, code=code, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
