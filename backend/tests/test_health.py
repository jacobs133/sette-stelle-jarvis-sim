"""Test per /api/v1/health, /api/v1/providers/ollama/health e vincoli di config."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.providers.base import ProviderHealth
from tests.conftest import StubModelProvider, build_test_client


def test_health_reports_model_ready() -> None:
    client, _ = build_test_client()
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["connected"] is True
    assert body["status"] == "model_ready"
    assert body["ollama_available"] is True
    assert body["model_available"] is True
    assert body["installed_models"] == ["llama3.1:8b"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert "x-request-id" in response.headers


def test_health_distinguishes_ollama_unreachable() -> None:
    provider = StubModelProvider(
        health=ProviderHealth(
            provider="ollama",
            status="ollama_unreachable",
            available=False,
            model_available=False,
            configured_model="llama3.1:8b",
            installed_models=[],
            message="Ollama non raggiungibile.",
        )
    )
    client, _ = build_test_client(provider=provider)
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["connected"] is True
    assert body["status"] == "ollama_unreachable"
    assert body["ollama_available"] is False
    assert body["model_available"] is False


def test_health_distinguishes_model_missing() -> None:
    provider = StubModelProvider(
        health=ProviderHealth(
            provider="ollama",
            status="model_missing",
            available=True,
            model_available=False,
            configured_model="qwen2.5:14b",
            installed_models=["llama3.1:8b"],
            message="Modello mancante.",
        )
    )
    client, _ = build_test_client(provider=provider)
    response = client.get("/api/v1/providers/ollama/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "model_missing"
    assert body["available"] is True
    assert body["model_available"] is False
    assert body["installed_models"] == ["llama3.1:8b"]


def test_cors_allows_configured_origin_and_blocks_unknown() -> None:
    client, _ = build_test_client()
    allowed = client.options(
        "/api/v1/health",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:3000"

    blocked = client.options(
        "/api/v1/health",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert blocked.headers.get("access-control-allow-origin") is None


def test_config_rejects_non_loopback_host() -> None:
    with pytest.raises(ValidationError):
        Settings(host="0.0.0.0")


def test_config_rejects_wildcard_cors() -> None:
    with pytest.raises(ValidationError):
        Settings(cors_origins="*")


def test_config_rejects_credentials_in_ollama_url() -> None:
    with pytest.raises(ValidationError):
        Settings(ollama_url="http://user:pass@127.0.0.1:11434")
