"""Logging strutturato in formato JSON, privo di contenuti personali.

Per impostazione predefinita non vengono mai registrati testi di prompt,
risposte del modello, cronologia conversazioni o credenziali.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any

# Solo metadati tecnici sicuri possono essere inclusi nel payload JSON.
_ALLOWED_EXTRA_KEYS = frozenset(
    {
        "event",
        "request_id",
        "method",
        "path",
        "status_code",
        "duration_ms",
        "provider",
        "model",
        "conversation_id",
        "message_id",
        "error_code",
        "readiness",
        "voice_component",
    }
)


class JsonLogFormatter(logging.Formatter):
    """Formatter che serializza ogni record come singola riga JSON UTF-8."""

    def format(self, record: logging.LogRecord) -> str:
        from app.security.auth import redact_secrets

        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_secrets(record.getMessage()),
        }
        for key in _ALLOWED_EXTRA_KEYS:
            if hasattr(record, key):
                value = getattr(record, key)
                if value is not None:
                    payload[key] = redact_secrets(value) if isinstance(value, str) else value
        if record.exc_info:
            payload["exception_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    """Configura il logger applicativo ``jarvis`` evitando duplicazioni."""
    logger = logging.getLogger("jarvis")
    logger.setLevel(level.upper())
    logger.propagate = False

    if not logger.handlers:
        if sys.stdout is not None:
            handler: logging.Handler = logging.StreamHandler(stream=sys.stdout)
            handler.setFormatter(JsonLogFormatter())
        else:
            handler = logging.NullHandler()
        logger.addHandler(handler)
    else:
        for handler in logger.handlers:
            if not isinstance(handler, logging.NullHandler):
                handler.setFormatter(JsonLogFormatter())
