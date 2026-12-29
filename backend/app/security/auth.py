"""Autenticazione Bearer per-sessione sul canale loopback locale (JARVIS v0.4.0 F1).

Garanzie:
- Confronto in tempo costante (``hmac.compare_digest``).
- Fail-closed di default (``auth_mode="required"``): se nessun token viene fornito
  via ``JARVIS_SESSION_TOKEN``, genera un segreto effimero CRNG da 256 bit in memoria.
- Rifiuta esplicitamente eventuali token passati in query string per evitare leak nei log.
- Non scrive mai il valore del token in log, eccezioni, repr o risposte HTTP.
"""

from __future__ import annotations

import hmac
import logging
import re
import secrets
from dataclasses import dataclass, field
from typing import Literal

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

logger = logging.getLogger("jarvis.security")

AuthMode = Literal["required", "disabled_for_tests"]
RuntimeMode = Literal["release", "dev", "test"]

MIN_TOKEN_LENGTH = 32
_QUERY_TOKEN_KEYS = frozenset({"token", "access_token", "auth_token", "session_token", "bearer"})
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/=]{8,}", re.IGNORECASE)
_API_KEY_PREFIX_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}")
_SECRET_KV_RE = re.compile(
    r"(?i)\b(authorization|session_token|access_token|jarvis_session_token|api_key|password|secret)\b"
    r"(\s*[:=]\s*['\"]?)([^\s'\",;}]+)"
)


def redact_secrets(text: str) -> str:
    """Rimuove token Bearer, prefissi API key e valori di chiavi sensibili da stringhe diagnostiche."""
    if not text:
        return text
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", text)
    cleaned = _API_KEY_PREFIX_RE.sub("[REDACTED]", cleaned)
    cleaned = _SECRET_KV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", cleaned)
    return cleaned


def extract_bearer_token(header_value: str | None) -> str | None:
    """Estrae il token da ``Authorization: Bearer <token>`` senza loggarlo."""
    if not header_value:
        return None
    parts = header_value.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token if token else None


def has_query_token(query_params: dict[str, str] | object) -> bool:
    """Rileva tentativi di passare token nella query string (vietati per sicurezza)."""
    keys = query_params.keys() if hasattr(query_params, "keys") else ()
    return any(str(k).strip().lower() in _QUERY_TOKEN_KEYS for k in keys)


def generate_session_token() -> str:
    """Genera un token crittograficamente sicuro da 256 bit (64 caratteri esadecimali)."""
    return secrets.token_hex(32)


def generate_instance_id() -> str:
    """Genera un identificativo pubblico univoco per questa istanza del processo backend."""
    return secrets.token_hex(16)


@dataclass(frozen=True, slots=True)
class SessionAuthConfig:
    auth_mode: AuthMode = "required"
    runtime_mode: RuntimeMode = "dev"
    configured_token: str | None = field(default=None, repr=False)
    instance_id: str | None = None
    api_prefix: str = "/api/"


class SessionAuthManager:
    """Detiene in memoria il token attivo della sessione corrente e valida le richieste."""

    def __init__(self, config: SessionAuthConfig) -> None:
        self._runtime_mode: RuntimeMode = config.runtime_mode
        self._api_prefix = config.api_prefix
        self._instance_id = (
            config.instance_id.strip()
            if config.instance_id and config.instance_id.strip()
            else generate_instance_id()
        )

        # In release l'autenticazione non può mai essere disabilitata, nemmeno per errore di env.
        if config.runtime_mode == "release" and config.auth_mode != "required":
            raise ValueError(
                "JARVIS_AUTH_MODE=disabled_for_tests è vietato in modalità release."
            )

        self._auth_required = config.auth_mode == "required"
        raw_token = config.configured_token.strip() if config.configured_token else ""

        if self._auth_required:
            if raw_token:
                if config.runtime_mode == "release" and len(raw_token) < MIN_TOKEN_LENGTH:
                    raise ValueError(
                        f"JARVIS_SESSION_TOKEN troppo corto in release (minimo {MIN_TOKEN_LENGTH} caratteri)."
                    )
                self._active_token = raw_token
            else:
                # Fail-closed: genera un token effimero da 256 bit in memoria.
                self._active_token = generate_session_token()
        else:
            self._active_token = raw_token

    @property
    def auth_required(self) -> bool:
        return self._auth_required

    @property
    def runtime_mode(self) -> RuntimeMode:
        return self._runtime_mode

    @property
    def instance_id(self) -> str:
        return self._instance_id

    @property
    def api_prefix(self) -> str:
        return self._api_prefix

    def verify_header(self, authorization_header: str | None) -> bool:
        """Verifica in tempo costante l'header ``Authorization: Bearer <token>``."""
        if not self._auth_required:
            return True
        provided = extract_bearer_token(authorization_header)
        if not provided or not self._active_token:
            return False
        return hmac.compare_digest(provided.encode("utf-8"), self._active_token.encode("utf-8"))

    def is_protected_path(self, path: str) -> bool:
        return path.startswith(self._api_prefix)

    def __repr__(self) -> str:
        return (
            f"SessionAuthManager(auth_required={self._auth_required!r}, "
            f"runtime_mode={self._runtime_mode!r}, instance_id={self._instance_id!r})"
        )


class SessionAuthMiddleware(BaseHTTPMiddleware):
    """Middleware ASGI che impone autenticazione Bearer su tutte le route ``/api/*``."""

    def __init__(self, app: ASGIApp, *, auth_manager: SessionAuthManager) -> None:
        super().__init__(app)
        self._auth = auth_manager

    async def dispatch(self, request: Request, call_next) -> Response:
        # I preflight CORS OPTIONS non trasportano credenziali e devono passare al CORSMiddleware.
        if request.method == "OPTIONS" or not self._auth.is_protected_path(request.url.path):
            response = await call_next(request)
            response.headers["X-Jarvis-Instance-Id"] = self._auth.instance_id
            return response

        if self._auth.auth_required:
            # Rifiuta sempre eventuali token passati in query string (anche se l'header fosse presente).
            if has_query_token(request.query_params):
                request_id = getattr(request.state, "request_id", None)
                logger.warning(
                    "Tentativo di autenticazione tramite query string rifiutato",
                    extra={
                        "event": "auth_query_token_rejected",
                        "request_id": request_id,
                        "method": request.method,
                        "path": request.url.path,
                        "status_code": 401,
                        "error_code": "auth_query_token_forbidden",
                    },
                )
                return JSONResponse(
                    status_code=401,
                    content={
                        "error": "Autenticazione tramite query string non consentita. Usa l'header Authorization: Bearer.",
                        "code": "auth_query_token_forbidden",
                        "request_id": request_id,
                    },
                    headers={
                        "WWW-Authenticate": "Bearer",
                        "Cache-Control": "no-store",
                        "X-Content-Type-Options": "nosniff",
                        "X-Jarvis-Instance-Id": self._auth.instance_id,
                    },
                )

            if not self._auth.verify_header(request.headers.get("authorization")):
                request_id = getattr(request.state, "request_id", None)
                logger.warning(
                    "Richiesta API locale non autenticata rifiutata",
                    extra={
                        "event": "auth_unauthorized",
                        "request_id": request_id,
                        "method": request.method,
                        "path": request.url.path,
                        "status_code": 401,
                        "error_code": "unauthorized",
                    },
                )
                return JSONResponse(
                    status_code=401,
                    content={
                        "error": "Autenticazione di sessione richiesta o token non valido.",
                        "code": "unauthorized",
                        "request_id": request_id,
                    },
                    headers={
                        "WWW-Authenticate": "Bearer",
                        "Cache-Control": "no-store",
                        "X-Content-Type-Options": "nosniff",
                        "X-Jarvis-Instance-Id": self._auth.instance_id,
                    },
                )

        response = await call_next(request)
        response.headers["X-Jarvis-Instance-Id"] = self._auth.instance_id
        return response
