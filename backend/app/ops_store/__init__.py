"""Archivio operativo locale indipendente (``operations.db``) — JARVIS v0.4.0 F1."""

from app.ops_store.repository import NoOpOperationsStore, OperationsStore
from app.ops_store.schema import OPERATIONS_SCHEMA_VERSION, apply_operations_migrations

__all__ = [
    "NoOpOperationsStore",
    "OPERATIONS_SCHEMA_VERSION",
    "OperationsStore",
    "apply_operations_migrations",
]
