"""Test completi per JARVIS v0.4.0 F1: Auth loopback, EventBus, SSE, operations.db, hardware."""

from __future__ import annotations

import asyncio
import secrets
import sys
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.events.bus import EventBus
from app.main import create_app
from app.ops_store.repository import OperationsStore
from app.routing.hardware import LocalHardwareMonitor
from app.security.auth import (
    SessionAuthConfig,
    SessionAuthManager,
    redact_secrets,
)
from tests.conftest import StubModelProvider


def _make_auth_app(
    *,
    token: str | None = None,
    instance_id: str | None = None,
    data_dir: Path | None = None,
    runtime_mode: str = "dev",
) -> tuple[TestClient, str, str]:
    active_token = token or secrets.token_hex(32)
    active_instance = instance_id or secrets.token_hex(16)
    settings = Settings(
        host="127.0.0.1",
        port=8000,
        ollama_url="http://127.0.0.1:11434",
        ollama_model="llama3.1:8b",
        runtime_mode=runtime_mode,  # type: ignore[arg-type]
        auth_mode="required",
        session_token=active_token,
        instance_id=active_instance,
        data_dir=str(data_dir) if data_dir is not None else None,
        memory_enabled=False,
    )
    app = create_app(settings=settings, provider=StubModelProvider())
    return TestClient(app), active_token, active_instance


def test_missing_token_returns_401() -> None:
    client, _token, instance_id = _make_auth_app()
    resp = client.get("/api/v1/health")
    assert resp.status_code == 401
    assert resp.headers["x-jarvis-instance-id"] == instance_id
    assert resp.headers["www-authenticate"] == "Bearer"
    assert resp.headers["cache-control"] == "no-store"
    assert "x-request-id" in resp.headers


def test_wrong_token_returns_401() -> None:
    client, _token, _instance_id = _make_auth_app()
    resp = client.get(
        "/api/v1/health",
        headers={"Authorization": f"Bearer {secrets.token_hex(32)}"},
    )
    assert resp.status_code == 401


def test_query_string_token_is_rejected_with_401() -> None:
    client, token, _instance_id = _make_auth_app()
    resp = client.get(f"/api/v1/health?token={token}")
    assert resp.status_code == 401
    assert token not in resp.text

    # Anche se l'header corretto è presente, il token in query string resta vietato.
    resp_both = client.get(
        f"/api/v1/events/status?access_token={token}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp_both.status_code == 401


def test_valid_token_grants_access_and_exposes_instance_id() -> None:
    client, token, instance_id = _make_auth_app()
    resp = client.get(
        "/api/v1/health",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["connected"] is True
    assert body["instance_id"] == instance_id
    assert resp.headers["x-jarvis-instance-id"] == instance_id


def test_previous_session_token_is_invalid_after_restart() -> None:
    _client1, old_token, old_instance = _make_auth_app()
    client2, new_token, new_instance = _make_auth_app()
    assert old_token != new_token
    assert old_instance != new_instance

    old_resp = client2.get(
        "/api/v1/health",
        headers={"Authorization": f"Bearer {old_token}"},
    )
    assert old_resp.status_code == 401

    new_resp = client2.get(
        "/api/v1/health",
        headers={"Authorization": f"Bearer {new_token}"},
    )
    assert new_resp.status_code == 200


def test_release_mode_forbids_disabled_auth_and_short_token() -> None:
    with pytest.raises(ValidationError):
        Settings(runtime_mode="release", auth_mode="disabled_for_tests")

    with pytest.raises(ValueError):
        SessionAuthManager(
            SessionAuthConfig(
                auth_mode="required",
                runtime_mode="release",
                configured_token="short",
            )
        )


def test_cors_preflight_allows_authorization_and_last_event_id() -> None:
    client, _token, _instance_id = _make_auth_app()
    resp = client.options(
        "/api/v1/events",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization, Last-Event-ID",
        },
    )
    assert resp.status_code == 200
    allow_headers = resp.headers.get("access-control-allow-headers", "").lower()
    assert "authorization" in allow_headers
    assert "last-event-id" in allow_headers


def test_event_bus_replay_backpressure_and_redaction() -> None:
    async def _run() -> None:
        bus = EventBus(max_history=10, subscriber_queue_size=8)
        sub_live = bus.subscribe()

        for i in range(1, 15):
            bus.publish("system.tick", {"seq": i, "session_token": "SECRET_VALUE"})

        # Backpressure: non ha bloccato il producer e ha scartato i messaggi più vecchi.
        assert bus.stats()["total_dropped"] >= 6
        assert sub_live.dropped_count >= 6
        first = await sub_live.get(timeout=0.5)
        assert first is not None
        assert first.data["session_token"] == "[REDACTED]"
        assert first.id >= 7
        sub_live.close()

        # Replay con gap rilevato per Last-Event-ID troppo vecchio.
        sub_gap = bus.subscribe(last_event_id=1)
        assert sub_gap.gap_detected is True
        replayed = await sub_gap.get(timeout=0.5)
        assert replayed is not None
        assert replayed.id == 5
        sub_gap.close()

        # Replay preciso senza gap.
        sub_ok = bus.subscribe(last_event_id=12)
        assert sub_ok.gap_detected is False
        msg13 = await sub_ok.get(timeout=0.5)
        msg14 = await sub_ok.get(timeout=0.5)
        assert msg13 is not None and msg13.id == 13
        assert msg14 is not None and msg14.id == 14
        sub_ok.close()

        bus.close()

    asyncio.run(_run())


def test_sse_endpoint_requires_auth_and_replays_last_event_id() -> None:
    token = secrets.token_hex(32)
    instance_id = secrets.token_hex(16)
    bus = EventBus()
    bus.publish("lifecycle.started", {"step": 1})
    bus.publish("system.telemetry", {"step": 2})

    settings = Settings(
        host="127.0.0.1",
        port=8000,
        auth_mode="required",
        session_token=token,
        instance_id=instance_id,
        memory_enabled=False,
        sse_heartbeat_seconds=1.0,
    )
    app = create_app(settings=settings, provider=StubModelProvider(), event_bus=bus)
    client = TestClient(app)

    assert client.get("/api/v1/events").status_code == 401
    assert client.get("/api/v1/events", headers={"Authorization": "Bearer wrong"}).status_code == 401

    with client.stream(
        "GET",
        "/api/v1/events",
        headers={"Authorization": f"Bearer {token}", "Last-Event-ID": "1"},
    ) as resp:
        assert resp.status_code == 200
        lines: list[str] = []
        for line in resp.iter_lines():
            lines.append(line)
            if '"step": 2' in line:
                break
        joined = "\n".join(lines)
        assert "event: stream.connected" in joined
        assert "event: system.telemetry" in joined
        assert '"step": 1' not in joined


def test_operations_db_persists_recovers_and_backs_up(tmp_path: Path) -> None:
    store = OperationsStore(data_dir=tmp_path)
    assert store.db_path == tmp_path / "database" / "operations.db"
    assert store.integrity_check() is True

    sid = store.start_session(instance_id="inst-1", app_version="0.3.5", runtime_mode="dev")
    store.record_audit_event(
        event_type="auth.test",
        outcome="allowed",
        target_summary="Authorization: Bearer super_secret_token",
        metadata={"token": "SHOULD_NOT_APPEAR"},
    )
    backup = store.create_backup(label="f1_test")
    assert backup is not None and backup.is_file()
    store.close()

    # Simula riavvio dopo crash (sessione 'inst-1' ancora in stato running).
    store2 = OperationsStore(data_dir=tmp_path)
    interrupted = store2.mark_unclean_sessions_interrupted(current_instance_id="inst-2")
    assert interrupted == 1
    sessions = store2.list_runtime_sessions(limit=5)
    assert any(s["id"] == sid and s["status"] == "interrupted" for s in sessions)

    audits = store2.list_audit_events(limit=5)
    assert len(audits) == 1
    assert audits[0]["metadata"]["token"] == "[REDACTED]"
    assert "super_secret_token" not in (audits[0]["target_summary"] or "")
    store2.close()


def test_redact_secrets_strips_bearer_and_kv() -> None:
    raw = "ERR Authorization: Bearer abcdef1234567890 session_token=xyz987"
    redacted = redact_secrets(raw)
    assert "abcdef1234567890" not in redacted
    assert "xyz987" not in redacted
    assert "[REDACTED]" in redacted


def test_hardware_monitor_psutil_and_windows_fallback_note(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_psutil = types.ModuleType("psutil")
    calls = {"count": 0}

    def _fake_cpu(interval=None):  # type: ignore[no-untyped-def]
        calls["count"] += 1
        return 0.0 if calls["count"] == 1 else 42.5

    class _Vm:
        total = 128 * (1024**3)
        used = 32 * (1024**3)
        available = 96 * (1024**3)

    fake_psutil.cpu_percent = _fake_cpu  # type: ignore[attr-defined]
    fake_psutil.virtual_memory = lambda: _Vm()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)

    monitor = LocalHardwareMonitor(cache_ttl_seconds=0.5)
    snap = monitor.snapshot(force_refresh=True)
    assert snap.cpu_percent == 42.5
    assert snap.ram_total_gb == 128.0
    assert snap.detection_source.startswith("psutil")
