"""Test suite per JARVIS v0.4.0 F2: Permission Manager, Path Guard, Audit Log, GPU Leases e Settings v2."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path

import pytest

from app.events.bus import EventBus
from app.ops_store.repository import OperationsStore
from app.routing.base import HardwareMonitor, HardwareSnapshot, ModelProfile
from app.routing.leases import GpuLeaseCoordinator, LeaseConfig
from app.security.audit import AuditService
from app.security.path_guard import PathGuard, capture_file_identity
from app.security.permissions import (
    PermissionError as JarvisPermissionError,
    PermissionManager,
    PermissionRequest,
)
from app.settings_store import APP_SETTINGS_SCHEMA_VERSION, AppSettingsStore


class _FakeHardwareMonitor(HardwareMonitor):
    def __init__(self, *, vram_total: float | None = 24.0, vram_available: float | None = 20.0) -> None:
        self._snap = HardwareSnapshot(
            ram_total_gb=128.0,
            ram_used_gb=24.0,
            ram_available_gb=104.0,
            cpu_percent=12.0,
            gpu_name="NVIDIA GeForce RTX 4090",
            gpu_vendor="nvidia",
            gpu_percent=15.0,
            vram_total_gb=vram_total,
            vram_used_gb=(vram_total - vram_available) if (vram_total is not None and vram_available is not None) else None,
            vram_available_gb=vram_available,
            detection_source="test",
        )

    def snapshot(self, *, force_refresh: bool = False) -> HardwareSnapshot:
        return self._snap


def _build_stack(tmp_path: Path, allowed_roots: list[Path] | None = None):
    ops = OperationsStore(data_dir=tmp_path)
    bus = EventBus()
    audit = AuditService(ops_store=ops, event_bus=bus)
    pg = PathGuard(allowed_roots=allowed_roots or [], denied_paths=[tmp_path / "database"])
    pm = PermissionManager(ops_store=ops, audit=audit, path_guard=pg, event_bus=bus)
    return ops, bus, audit, pg, pm


def test_path_guard_blocks_traversal_unc_ads_denylist_and_allows_confined(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    safe_file = root / "note.txt"
    safe_file.write_text("ok", encoding="utf-8")

    pg = PathGuard(allowed_roots=[root], denied_paths=[tmp_path / "database"])

    ok = pg.validate(str(safe_file), mode="read", must_exist=True)
    assert ok.allowed is True
    assert ok.identity is not None
    assert pg.validate(str(safe_file), mode="read", expected_identity=capture_file_identity(safe_file)).allowed is True

    # Path traversal
    assert pg.validate(str(root / ".." / "secret.txt")).violation_code == "path_traversal_detected"
    # UNC path
    assert pg.validate(r"\\server\share\file.txt").violation_code == "unc_or_device_path_blocked"
    # NTFS ADS
    assert pg.validate(r"C:\safe\file.txt:hidden").violation_code == "ntfs_ads_blocked"
    # Windows reserved name
    assert pg.validate(r"C:\safe\NUL.txt").violation_code == "windows_reserved_name"
    # Outside allowlist (prefix confusion test)
    sibling = tmp_path / "workspace_other"
    sibling.mkdir()
    sibling_file = sibling / "x.txt"
    sibling_file.write_text("no", encoding="utf-8")
    assert pg.validate(str(sibling_file)).violation_code == "outside_allowed_roots"
    # Cannot delete root itself
    assert pg.validate(str(root), mode="delete").violation_code == "delete_root_blocked"
    # Symlink blocked
    link = root / "link.txt"
    try:
        link.symlink_to(safe_file)
        assert pg.validate(str(link)).violation_code == "symlink_or_junction_blocked"
    except OSError:
        pass


def test_audit_log_is_append_only_and_redacts_secrets(tmp_path: Path) -> None:
    ops, _bus, audit, _pg, _pm = _build_stack(tmp_path)
    try:
        event_id = audit.record(
            event_type="permission.violation",
            outcome="denied",
            actor="agent",
            severity="warning",
            target_summary="Authorization: Bearer supersecretvalue12345",
            metadata={"token": "abcdef123456", "nested": {"password": "pw"}},
        )
        rows = audit.query(event_type="permission.violation")
        assert len(rows) == 1
        assert "supersecretvalue12345" not in (rows[0]["target_summary"] or "")
        assert rows[0]["metadata"]["token"] == "[REDACTED]"
        assert rows[0]["metadata"]["nested"]["password"] == "[REDACTED]"

        # Verifica trigger SQLite append-only direttamente su operations.db
        conn = sqlite3.connect(str(ops.db_path))
        try:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE audit_events SET outcome = 'tampered' WHERE id = ?", (event_id,))
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM audit_events WHERE id = ?", (event_id,))
        finally:
            conn.close()
    finally:
        ops.close()


def test_permission_manager_high_rules_taint_and_grants(tmp_path: Path) -> None:
    root = tmp_path / "docs"
    root.mkdir()
    target = root / "a.txt"
    target.write_text("ciao", encoding="utf-8")
    ops, _bus, _audit, _pg, pm = _build_stack(tmp_path, allowed_roots=[root])
    try:
        # Claimed risk downgrade ignorato su operazione HIGH
        ev = pm.evaluate(
            PermissionRequest(
                operation="os.powershell",
                target_summary="Get-Process",
                claimed_risk="low",
                actor="agent",
                agent_id="dev",
            )
        )
        assert ev.allowed is False
        assert ev.effective_risk == "high"
        assert ev.approval_id is not None
        assert ev.warnings

        # Impossibile approvare HIGH via voce
        with pytest.raises(JarvisPermissionError):
            pm.decide_approval(ev.approval_id, approve=True, channel="voice", decided_by="voice_engine")

        # Impossibile approvare HIGH con allow_always
        with pytest.raises(JarvisPermissionError):
            pm.decide_approval(ev.approval_id, approve=True, channel="ui", decided_by="user_ui", allow_always=True)

        # Impossibile creare grant HIGH
        with pytest.raises(JarvisPermissionError):
            pm.create_grant(scope="shell", target_pattern="*", risk_level="high")

        # Approvazione monouso via UI valida una sola volta
        pm.decide_approval(ev.approval_id, approve=True, channel="ui", decided_by="user_ui")
        first_use = pm.evaluate(
            PermissionRequest(
                operation="os.powershell",
                target_summary="Get-Process",
                actor="agent",
                agent_id="dev",
                approval_id=ev.approval_id,
            )
        )
        assert first_use.allowed is True

        second_use = pm.evaluate(
            PermissionRequest(
                operation="os.powershell",
                target_summary="Get-Process",
                actor="agent",
                agent_id="dev",
                approval_id=ev.approval_id,
            )
        )
        assert second_use.allowed is False

        # Taint escalation: fs.read (low) -> medium quando influenzato da pagina web
        tainted_ev = pm.evaluate(
            PermissionRequest(
                operation="fs.read",
                target_summary=str(target),
                target_path=str(target),
                tainted=True,
                taint_sources=("web",),
            )
        )
        assert tainted_ev.escalated_by_taint is True
        assert tainted_ev.effective_risk == "medium"
        assert tainted_ev.allowed is False

        # Grant temporaneo e revoca globale
        g = pm.create_grant(scope="filesystem", target_pattern=str(root), risk_level="low")
        allowed_ev = pm.evaluate(
            PermissionRequest(operation="fs.read", target_summary=str(target), target_path=str(target))
        )
        assert allowed_ev.allowed is True
        assert allowed_ev.grant_id == g["id"]
        assert pm.revoke_all_grants() == 1
        assert pm.list_grants() == []
    finally:
        ops.close()


def test_gpu_lease_coordinator_ollama_budget_ttl_and_queue(tmp_path: Path) -> None:
    ops, bus, audit, _pg, _pm = _build_stack(tmp_path)
    hw = _FakeHardwareMonitor(vram_total=24.0, vram_available=18.0)
    coord = GpuLeaseCoordinator(
        hardware_monitor=hw,
        config=LeaseConfig(safety_margin_gb=1.5, default_ttl_seconds=10.0),
        audit=audit,
        event_bus=bus,
    )
    try:
        # Modello Ollama già residente in VRAM
        coord.sync_ollama_models([ModelProfile(name="qwen3.5:27b", estimated_vram_gb=16.0, loaded_in_vram=True)])
        first = coord.try_acquire(workload="chat", owner="chat:1", model="qwen3.5:27b", requested_vram_gb=16.0)
        assert first.acquired is True and first.lease is not None

        # Secondo modello pesante viene differito per evitare thrashing/OOM
        second = coord.try_acquire(workload="bg_agent", owner="agent:bg", model="llama3.1:70b", requested_vram_gb=15.0)
        assert second.acquired is False

        # Lease leggera CPU non viene bloccata
        cpu_lease = coord.try_acquire(workload="voice_rt", owner="voice:1", model="whisper:small", requested_vram_gb=0.0)
        assert cpu_lease.acquired is True and cpu_lease.lease is not None
        coord.release(cpu_lease.lease.id)

        # Async release via context manager
        async def _check_ctx():
            coord.release(first.lease.id)
            async with coord.lease_context(workload="chat", owner="ctx", model="qwen3.5:8b", requested_vram_gb=5.0) as res:
                assert res.acquired is True
                assert len(coord.list_leases()["active"]) == 1
            assert len(coord.list_leases()["active"]) == 0

        asyncio.run(_check_ctx())
    finally:
        ops.close()


def test_settings_store_v2_migration_and_backup(tmp_path: Path) -> None:
    sdir = tmp_path / "settings"
    sdir.mkdir()
    (sdir / "app_settings.json").write_text(
        json.dumps({"schema_version": 1, "theme": "light", "model": "qwen2.5:14b"}),
        encoding="utf-8",
    )
    (sdir / "router.json").write_text(
        json.dumps({"enabled": True, "mode": "quality", "speed_quality_bias": 0.9}),
        encoding="utf-8",
    )
    (sdir / "voice.json").write_text(
        json.dumps({"enabled": True, "stt_model": "medium", "tts_speed": 1.2}),
        encoding="utf-8",
    )
    (sdir / "updater.json").write_text(
        json.dumps({"autoCheckOnStart": False, "autoInstall": False, "checkIntervalHours": 12}),
        encoding="utf-8",
    )

    store = AppSettingsStore(sdir / "app_settings.json")
    loaded = store.load()
    assert loaded["schema_version"] == APP_SETTINGS_SCHEMA_VERSION
    assert loaded["theme"] == "light"
    assert loaded["model"] == "qwen2.5:14b"
    assert loaded["router"]["mode"] == "quality"
    assert loaded["router"]["speed_quality_bias"] == 0.9
    assert loaded["voice_engine"]["stt_model"] == "medium"
    assert loaded["tts_speed"] == 1.2
    assert loaded["updater"]["auto_check_on_start"] is False
    assert loaded["updater"]["check_interval_hours"] == 12
    assert set(loaded["migrated_from"]) == {"router.json", "voice.json", "updater.json"}
    assert len(store.last_migration_backups) >= 3
