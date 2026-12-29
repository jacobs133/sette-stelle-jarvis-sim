"""Repository thread-safe per ``operations.db`` (JARVIS v0.4.0 F1)."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.ops_store.schema import (
    OPERATIONS_SCHEMA_VERSION,
    apply_operations_migrations,
    backup_operations_db,
    configure_operations_connection,
    utc_now_iso,
)
from app.security.auth import redact_secrets

_SENSITIVE_META_KEYS = frozenset(
    {
        "token",
        "session_token",
        "access_token",
        "authorization",
        "jarvis_session_token",
        "password",
        "secret",
        "api_key",
        "private_key",
    }
)


def _redact_metadata(value: Any, *, _depth: int = 0) -> Any:
    if _depth > 6:
        return "[TRUNCATED]"
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            ks = str(k)
            if ks.strip().lower() in _SENSITIVE_META_KEYS:
                cleaned[ks] = "[REDACTED]"
            else:
                cleaned[ks] = _redact_metadata(v, _depth=_depth + 1)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_redact_metadata(v, _depth=_depth + 1) for v in value]
    if isinstance(value, str):
        return redact_secrets(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_secrets(str(value))


class OperationsStore:
    """Gestore persistente SQLite indipendente per sessioni runtime, task, audit e metriche."""

    def __init__(self, *, data_dir: Path | None = None, db_path: Path | None = None) -> None:
        if db_path is not None:
            self._db_path = db_path
            self._backup_dir = db_path.parent / "backups"
        elif data_dir is not None:
            self._db_path = data_dir / "database" / "operations.db"
            self._backup_dir = data_dir / "database" / "backups"
        else:
            raise ValueError("Specificare data_dir oppure db_path per OperationsStore.")

        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._backup_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        configure_operations_connection(self._conn)
        self._schema_version = apply_operations_migrations(
            self._conn,
            db_path=self._db_path,
            backup_dir=self._backup_dir,
        )
        self._closed = False

    @property
    def enabled(self) -> bool:
        return True

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def backup_dir(self) -> Path:
        return self._backup_dir

    @property
    def schema_version(self) -> int:
        return self._schema_version

    def integrity_check(self) -> bool:
        with self._lock:
            row = self._conn.execute("PRAGMA integrity_check").fetchone()
            return str(row[0]).lower() == "ok" if row else False

    def create_backup(self, label: str = "manual") -> Path | None:
        with self._lock:
            return backup_operations_db(
                self._conn,
                db_path=self._db_path,
                label=label,
                backup_dir=self._backup_dir,
            )

    def mark_unclean_sessions_interrupted(self, *, current_instance_id: str) -> int:
        """Segna come ``interrupted`` eventuali sessioni rimaste aperte dopo un crash."""
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE runtime_sessions
                SET status = 'interrupted', ended_at = ?, exit_reason = 'unclean_exit_detected'
                WHERE status = 'running' AND instance_id != ?
                """,
                (now, current_instance_id),
            )
            # Sicurezza crash recovery: task con step non-idempotenti interrotti vanno in 'needs_review'
            # (mai ri-eseguiti automaticamente); gli altri passano a 'paused'.
            self._conn.execute(
                """
                UPDATE tasks
                SET status = CASE
                    WHEN EXISTS (
                        SELECT 1 FROM task_steps
                        WHERE task_steps.task_id = tasks.id
                          AND task_steps.status = 'running'
                          AND task_steps.idempotent = 0
                    ) THEN 'needs_review'
                    ELSE 'paused'
                END,
                updated_at = ?,
                error = COALESCE(
                    error,
                    CASE
                        WHEN EXISTS (
                            SELECT 1 FROM task_steps
                            WHERE task_steps.task_id = tasks.id
                              AND task_steps.status = 'running'
                              AND task_steps.idempotent = 0
                        ) THEN 'Azione non idempotente interrotta da riavvio imprevisto: verifica manuale richiesta.'
                        ELSE 'Interrotto da riavvio imprevisto del backend.'
                    END
                )
                WHERE status = 'running'
                """,
                (now,),
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def start_session(self, *, instance_id: str, app_version: str, runtime_mode: str) -> str:
        session_row_id = str(uuid.uuid4())
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO runtime_sessions (id, instance_id, app_version, runtime_mode, started_at, status)
                VALUES (?, ?, ?, ?, ?, 'running')
                """,
                (session_row_id, instance_id, app_version, runtime_mode, now),
            )
            self._conn.commit()
        return session_row_id

    def end_session(self, session_row_id: str, *, status: str = "stopped", exit_reason: str = "graceful_shutdown") -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE runtime_sessions
                SET status = ?, ended_at = ?, exit_reason = ?
                WHERE id = ?
                """,
                (status, now, redact_secrets(exit_reason), session_row_id),
            )
            self._conn.commit()

    def record_audit_event(
        self,
        *,
        event_type: str,
        outcome: str,
        actor: str = "backend",
        severity: str = "info",
        task_id: str | None = None,
        target_summary: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> str:
        event_id = str(uuid.uuid4())
        safe_meta = _redact_metadata(dict(metadata)) if metadata else {}
        safe_target = redact_secrets(target_summary) if target_summary else None
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO audit_events
                    (id, event_type, severity, actor, task_id, target_summary, outcome, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    event_type.strip(),
                    severity.strip(),
                    actor.strip(),
                    task_id,
                    safe_target,
                    outcome.strip(),
                    json.dumps(safe_meta, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )
            self._conn.commit()
        return event_id

    def list_audit_events(self, *, limit: int = 50, event_type: str | None = None) -> list[dict[str, Any]]:
        safe_limit = max(1, min(500, limit))
        with self._lock:
            if event_type:
                rows = self._conn.execute(
                    """
                    SELECT id, event_type, severity, actor, task_id, target_summary, outcome, metadata_json, created_at
                    FROM audit_events
                    WHERE event_type = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (event_type.strip(), safe_limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT id, event_type, severity, actor, task_id, target_summary, outcome, metadata_json, created_at
                    FROM audit_events
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (safe_limit,),
                ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                parsed_meta = json.loads(row["metadata_json"])
            except (TypeError, json.JSONDecodeError):
                parsed_meta = {}
            result.append(
                {
                    "id": row["id"],
                    "event_type": row["event_type"],
                    "severity": row["severity"],
                    "actor": row["actor"],
                    "task_id": row["task_id"],
                    "target_summary": row["target_summary"],
                    "outcome": row["outcome"],
                    "metadata": parsed_meta,
                    "created_at": row["created_at"],
                }
            )
        return result

    def query_audit_events(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        event_type: str | None = None,
        severity: str | None = None,
        outcome: str | None = None,
        actor: str | None = None,
        task_id: str | None = None,
        search: str | None = None,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(500, limit))
        safe_offset = max(0, offset)
        clauses: list[str] = []
        params: list[Any] = []

        if event_type and event_type.strip():
            et = event_type.strip()
            if et.endswith("*"):
                clauses.append("event_type LIKE ?")
                params.append(et[:-1] + "%")
            else:
                clauses.append("event_type = ?")
                params.append(et)
        if severity and severity.strip():
            clauses.append("severity = ?")
            params.append(severity.strip().lower())
        if outcome and outcome.strip():
            clauses.append("outcome = ?")
            params.append(outcome.strip())
        if actor and actor.strip():
            clauses.append("actor = ?")
            params.append(actor.strip())
        if task_id and task_id.strip():
            clauses.append("task_id = ?")
            params.append(task_id.strip())
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            clauses.append("(event_type LIKE ? OR COALESCE(target_summary, '') LIKE ? OR outcome LIKE ? OR metadata_json LIKE ?)")
            params.extend([pattern, pattern, pattern, pattern])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.extend([safe_limit, safe_offset])

        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT id, event_type, severity, actor, task_id, target_summary, outcome, metadata_json, created_at
                FROM audit_events
                {where_sql}
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
                """,
                tuple(params),
            ).fetchall()

        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                parsed_meta = json.loads(row["metadata_json"])
            except (TypeError, json.JSONDecodeError):
                parsed_meta = {}
            result.append(
                {
                    "id": row["id"],
                    "event_type": row["event_type"],
                    "severity": row["severity"],
                    "actor": row["actor"],
                    "task_id": row["task_id"],
                    "target_summary": row["target_summary"],
                    "outcome": row["outcome"],
                    "metadata": parsed_meta,
                    "created_at": row["created_at"],
                }
            )
        return result

    def audit_summary(self) -> dict[str, Any]:
        with self._lock:
            total_row = self._conn.execute("SELECT COUNT(*) AS cnt FROM audit_events").fetchone()
            sev_rows = self._conn.execute(
                "SELECT severity, COUNT(*) AS cnt FROM audit_events GROUP BY severity"
            ).fetchall()
            out_rows = self._conn.execute(
                "SELECT outcome, COUNT(*) AS cnt FROM audit_events GROUP BY outcome"
            ).fetchall()
            viol_row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM audit_events WHERE event_type = 'permission.violation' OR outcome = 'denied'"
            ).fetchone()
            return {
                "total": int(total_row["cnt"]) if total_row else 0,
                "by_severity": {str(r["severity"]): int(r["cnt"]) for r in sev_rows},
                "by_outcome": {str(r["outcome"]): int(r["cnt"]) for r in out_rows},
                "recent_violations": int(viol_row["cnt"]) if viol_row else 0,
                "append_only": True,
            }

    def list_permission_policies(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, scope, agent_id, risk_level, decision, allowlist_json,
                       requires_confirmation, rate_limit_per_min, description, updated_at
                FROM permission_policies
                ORDER BY scope ASC, COALESCE(agent_id, '') ASC
                """
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            try:
                allowlist = json.loads(row["allowlist_json"])
            except (TypeError, json.JSONDecodeError):
                allowlist = []
            out.append(
                {
                    "id": row["id"],
                    "scope": row["scope"],
                    "agent_id": row["agent_id"],
                    "risk_level": row["risk_level"],
                    "decision": row["decision"],
                    "allowlist": allowlist if isinstance(allowlist, list) else [],
                    "requires_confirmation": bool(row["requires_confirmation"]),
                    "rate_limit_per_min": int(row["rate_limit_per_min"]),
                    "description": str(row["description"] or ""),
                    "updated_at": row["updated_at"],
                }
            )
        return out

    def upsert_permission_policy(self, policy: Mapping[str, Any]) -> dict[str, Any]:
        policy_id = str(policy.get("id") or f"pol:{policy['scope']}:{policy.get('agent_id') or '*'}")
        scope = str(policy["scope"]).strip()
        agent_id = str(policy["agent_id"]).strip() if policy.get("agent_id") else None
        risk_level = str(policy["risk_level"]).strip().lower()
        decision = str(policy["decision"]).strip().lower()
        allowlist = list(policy.get("allowlist") or [])
        requires_confirmation = 1 if policy.get("requires_confirmation") else 0
        rate_limit = max(1, min(6000, int(policy.get("rate_limit_per_min", 60))))
        description = str(policy.get("description") or "").strip()[:300]
        now = utc_now_iso()

        with self._lock:
            if agent_id is None:
                existing = self._conn.execute(
                    "SELECT id FROM permission_policies WHERE scope = ? AND agent_id IS NULL",
                    (scope,),
                ).fetchone()
            else:
                existing = self._conn.execute(
                    "SELECT id FROM permission_policies WHERE scope = ? AND agent_id = ?",
                    (scope, agent_id),
                ).fetchone()

            if existing:
                policy_id = str(existing["id"])
                self._conn.execute(
                    """
                    UPDATE permission_policies
                    SET risk_level = ?, decision = ?, allowlist_json = ?,
                        requires_confirmation = ?, rate_limit_per_min = ?,
                        description = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        risk_level,
                        decision,
                        json.dumps(allowlist, ensure_ascii=False),
                        requires_confirmation,
                        rate_limit,
                        description,
                        now,
                        policy_id,
                    ),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO permission_policies
                        (id, scope, agent_id, risk_level, decision, allowlist_json,
                         requires_confirmation, rate_limit_per_min, description, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        policy_id,
                        scope,
                        agent_id,
                        risk_level,
                        decision,
                        json.dumps(allowlist, ensure_ascii=False),
                        requires_confirmation,
                        rate_limit,
                        description,
                        now,
                    ),
                )
            self._conn.commit()
        return {
            "id": policy_id,
            "scope": scope,
            "agent_id": agent_id,
            "risk_level": risk_level,
            "decision": decision,
            "allowlist": allowlist,
            "requires_confirmation": bool(requires_confirmation),
            "rate_limit_per_min": rate_limit,
            "description": description,
            "updated_at": now,
        }

    def insert_permission_grant(self, grant: Mapping[str, Any]) -> dict[str, Any]:
        grant_id = str(grant.get("id") or uuid.uuid4())
        now = str(grant.get("created_at") or utc_now_iso())
        row = {
            "id": grant_id,
            "scope": str(grant["scope"]).strip(),
            "target_pattern": str(grant["target_pattern"]).strip(),
            "agent_id": str(grant["agent_id"]).strip() if grant.get("agent_id") else None,
            "risk_level": str(grant["risk_level"]).strip().lower(),
            "decision": str(grant.get("decision") or "allow").strip().lower(),
            "session_id": str(grant["session_id"]).strip() if grant.get("session_id") else None,
            "expires_at": str(grant["expires_at"]) if grant.get("expires_at") else None,
            "revoked_at": None,
            "created_at": now,
            "granted_by": str(grant.get("granted_by") or "user_ui").strip(),
            "note": redact_secrets(str(grant["note"]))[:300] if grant.get("note") else None,
            "max_uses": int(grant["max_uses"]) if grant.get("max_uses") is not None else None,
            "uses_count": 0,
        }
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO permission_grants
                    (id, scope, target_pattern, agent_id, risk_level, decision, session_id,
                     expires_at, revoked_at, created_at, granted_by, note, max_uses, uses_count)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["scope"],
                    row["target_pattern"],
                    row["agent_id"],
                    row["risk_level"],
                    row["decision"],
                    row["session_id"],
                    row["expires_at"],
                    row["revoked_at"],
                    row["created_at"],
                    row["granted_by"],
                    row["note"],
                    row["max_uses"],
                    row["uses_count"],
                ),
            )
            self._conn.commit()
        return row

    def list_permission_grants(self, *, include_inactive: bool = False) -> list[dict[str, Any]]:
        now = utc_now_iso()
        with self._lock:
            if include_inactive:
                rows = self._conn.execute(
                    """
                    SELECT id, scope, target_pattern, agent_id, risk_level, decision, session_id,
                           expires_at, revoked_at, created_at, granted_by, note, max_uses, uses_count
                    FROM permission_grants
                    ORDER BY created_at DESC
                    """
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT id, scope, target_pattern, agent_id, risk_level, decision, session_id,
                           expires_at, revoked_at, created_at, granted_by, note, max_uses, uses_count
                    FROM permission_grants
                    WHERE revoked_at IS NULL
                      AND (expires_at IS NULL OR expires_at > ?)
                      AND (max_uses IS NULL OR uses_count < max_uses)
                    ORDER BY created_at DESC
                    """,
                    (now,),
                ).fetchall()
        return [dict(r) for r in rows]

    def increment_grant_use(self, grant_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE permission_grants SET uses_count = uses_count + 1 WHERE id = ?",
                (grant_id,),
            )
            self._conn.commit()

    def revoke_permission_grant(self, grant_id: str) -> bool:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE permission_grants SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (now, grant_id),
            )
            self._conn.commit()
            return int(cur.rowcount or 0) > 0

    def revoke_all_permission_grants(self) -> int:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE permission_grants SET revoked_at = ? WHERE revoked_at IS NULL",
                (now,),
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def insert_approval(self, approval: Mapping[str, Any]) -> dict[str, Any]:
        approval_id = str(approval.get("id") or uuid.uuid4())
        now = str(approval.get("created_at") or utc_now_iso())
        safe_args = _redact_metadata(dict(approval.get("args_redacted") or {}))
        row = {
            "id": approval_id,
            "task_id": approval.get("task_id"),
            "agent_id": str(approval.get("agent_id") or "jarvis").strip(),
            "scope": str(approval.get("scope") or "system").strip(),
            "tool_name": str(approval["tool_name"]).strip(),
            "operation_key": str(approval.get("operation_key") or ""),
            "risk_level": str(approval["risk_level"]).strip().lower(),
            "target_summary": redact_secrets(str(approval["target_summary"]))[:500],
            "args_redacted_json": json.dumps(safe_args, ensure_ascii=False),
            "diff_preview": redact_secrets(str(approval["diff_preview"]))[:2000] if approval.get("diff_preview") else None,
            "reason": redact_secrets(str(approval["reason"]))[:500],
            "tainted": 1 if approval.get("tainted") else 0,
            "status": str(approval.get("status") or "pending"),
            "decision": approval.get("decision"),
            "decided_at": approval.get("decided_at"),
            "decided_by": approval.get("decided_by"),
            "approval_channel": approval.get("approval_channel"),
            "decision_note": redact_secrets(str(approval["decision_note"]))[:300] if approval.get("decision_note") else None,
            "expires_at": approval.get("expires_at"),
            "consumed_at": approval.get("consumed_at"),
            "created_at": now,
        }
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO approvals
                    (id, task_id, agent_id, scope, tool_name, operation_key, risk_level,
                     target_summary, args_redacted_json, diff_preview, reason, tainted,
                     status, decision, decided_at, decided_by, approval_channel,
                     decision_note, expires_at, consumed_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["task_id"],
                    row["agent_id"],
                    row["scope"],
                    row["tool_name"],
                    row["operation_key"],
                    row["risk_level"],
                    row["target_summary"],
                    row["args_redacted_json"],
                    row["diff_preview"],
                    row["reason"],
                    row["tainted"],
                    row["status"],
                    row["decision"],
                    row["decided_at"],
                    row["decided_by"],
                    row["approval_channel"],
                    row["decision_note"],
                    row["expires_at"],
                    row["consumed_at"],
                    row["created_at"],
                ),
            )
            self._conn.commit()
        return self._format_approval_row(row)

    @staticmethod
    def _format_approval_row(row: Mapping[str, Any] | sqlite3.Row) -> dict[str, Any]:
        raw_args = row["args_redacted_json"]
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else {}
        except (TypeError, json.JSONDecodeError):
            args = {}
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "agent_id": row["agent_id"],
            "scope": row["scope"],
            "tool_name": row["tool_name"],
            "operation_key": row["operation_key"],
            "risk_level": row["risk_level"],
            "target_summary": row["target_summary"],
            "args_redacted": args if isinstance(args, dict) else {},
            "diff_preview": row["diff_preview"],
            "reason": row["reason"],
            "tainted": bool(row["tainted"]),
            "status": row["status"],
            "decision": row["decision"],
            "decided_at": row["decided_at"],
            "decided_by": row["decided_by"],
            "approval_channel": row["approval_channel"],
            "decision_note": row["decision_note"],
            "expires_at": row["expires_at"],
            "consumed_at": row["consumed_at"],
            "created_at": row["created_at"],
        }

    def expire_stale_approvals(self) -> int:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE approvals
                SET status = 'expired'
                WHERE status = 'pending' AND expires_at IS NOT NULL AND expires_at <= ?
                """,
                (now,),
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        self.expire_stale_approvals()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM approvals WHERE id = ?",
                (approval_id,),
            ).fetchone()
        return self._format_approval_row(row) if row is not None else None

    def list_approvals(self, *, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        self.expire_stale_approvals()
        safe_limit = max(1, min(300, limit))
        with self._lock:
            if status and status.strip():
                rows = self._conn.execute(
                    "SELECT * FROM approvals WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status.strip().lower(), safe_limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM approvals ORDER BY created_at DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
        return [self._format_approval_row(r) for r in rows]

    def decide_approval(
        self,
        approval_id: str,
        *,
        status: str,
        decision: str,
        decided_by: str,
        approval_channel: str,
        decision_note: str | None = None,
    ) -> dict[str, Any] | None:
        now = utc_now_iso()
        safe_note = redact_secrets(decision_note)[:300] if decision_note else None
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE approvals
                SET status = ?, decision = ?, decided_at = ?, decided_by = ?,
                    approval_channel = ?, decision_note = ?
                WHERE id = ? AND status = 'pending'
                """,
                (status, decision, now, decided_by, approval_channel, safe_note, approval_id),
            )
            self._conn.commit()
            if int(cur.rowcount or 0) == 0:
                return None
            row = self._conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        return self._format_approval_row(row) if row is not None else None

    def consume_approval(self, approval_id: str) -> bool:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE approvals
                SET status = 'consumed', consumed_at = ?
                WHERE id = ? AND status = 'approved' AND consumed_at IS NULL
                """,
                (now, approval_id),
            )
            self._conn.commit()
            return int(cur.rowcount or 0) > 0

    def record_routing_history(self, entry: Mapping[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO routing_history
                    (id, timestamp, task_category, complexity, input_mode, mode,
                     selected_model, provider, selection_time_ms, fallback_used,
                     vram_available_gb, ram_available_gb, gpu_percent, cpu_percent)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(entry["id"]),
                    str(entry["timestamp"]),
                    str(entry["task_category"]),
                    float(entry["complexity"]),
                    str(entry["input_mode"]),
                    str(entry["mode"]),
                    str(entry["selected_model"]),
                    str(entry["provider"]),
                    float(entry["selection_time_ms"]),
                    1 if entry.get("fallback_used") else 0,
                    entry.get("vram_available_gb"),
                    entry.get("ram_available_gb"),
                    entry.get("gpu_percent"),
                    entry.get("cpu_percent"),
                ),
            )
            self._conn.commit()

    def list_routing_history(self, *, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(300, limit))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, timestamp, task_category, complexity, input_mode, mode,
                       selected_model, provider, selection_time_ms, fallback_used,
                       vram_available_gb, ram_available_gb, gpu_percent, cpu_percent
                FROM routing_history
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["fallback_used"] = bool(item["fallback_used"])
            out.append(item)
        return out

    # --- Tool Invocations (F3) ---

    def record_tool_invocation(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        inv_id = str(entry.get("id") or uuid.uuid4())
        now = str(entry.get("created_at") or utc_now_iso())
        safe_args = _redact_metadata(dict(entry.get("args_redacted") or {}))
        safe_result = _redact_metadata(entry.get("result")) if entry.get("result") is not None else None
        row = {
            "id": inv_id,
            "task_id": entry.get("task_id"),
            "step_id": entry.get("step_id"),
            "agent_id": str(entry.get("agent_id") or "jarvis").strip(),
            "tool_name": str(entry["tool_name"]).strip(),
            "risk_level": str(entry.get("risk_level") or "high").strip().lower(),
            "args_redacted_json": json.dumps(safe_args, ensure_ascii=False),
            "status": str(entry.get("status") or "unknown").strip().lower(),
            "output_summary": redact_secrets(str(entry["output_summary"]))[:800] if entry.get("output_summary") else None,
            "duration_ms": int(entry["duration_ms"]) if entry.get("duration_ms") is not None else None,
            "approval_id": entry.get("approval_id"),
            "error": redact_secrets(str(entry["error"]))[:600] if entry.get("error") else None,
            "tainted": 1 if entry.get("tainted") else 0,
            "result_json": json.dumps(safe_result, ensure_ascii=False)[:8000] if safe_result is not None else None,
            "canonical_path": str(entry["canonical_path"]) if entry.get("canonical_path") else None,
            "cancelled": 1 if entry.get("cancelled") else 0,
            "created_at": now,
        }
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tool_invocations
                    (id, task_id, step_id, agent_id, tool_name, risk_level,
                     args_redacted_json, status, output_summary, duration_ms,
                     approval_id, error, tainted, result_json, canonical_path,
                     cancelled, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["task_id"],
                    row["step_id"],
                    row["agent_id"],
                    row["tool_name"],
                    row["risk_level"],
                    row["args_redacted_json"],
                    row["status"],
                    row["output_summary"],
                    row["duration_ms"],
                    row["approval_id"],
                    row["error"],
                    row["tainted"],
                    row["result_json"],
                    row["canonical_path"],
                    row["cancelled"],
                    row["created_at"],
                ),
            )
            self._conn.commit()
        return self._format_tool_invocation(row)

    @staticmethod
    def _format_tool_invocation(row: Mapping[str, Any] | sqlite3.Row) -> dict[str, Any]:
        def _safe_json(val: Any, fallback: Any) -> Any:
            if not isinstance(val, str):
                return fallback
            try:
                return json.loads(val)
            except (TypeError, json.JSONDecodeError):
                return fallback

        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "step_id": row["step_id"],
            "agent_id": row["agent_id"],
            "tool_name": row["tool_name"],
            "risk_level": row["risk_level"],
            "args_redacted": _safe_json(row["args_redacted_json"], {}),
            "status": row["status"],
            "output_summary": row["output_summary"],
            "duration_ms": row["duration_ms"],
            "approval_id": row["approval_id"],
            "error": row["error"],
            "tainted": bool(row["tainted"]),
            "result": _safe_json(row["result_json"], None),
            "canonical_path": row["canonical_path"],
            "cancelled": bool(row["cancelled"]),
            "created_at": row["created_at"],
        }

    def list_tool_invocations(
        self,
        *,
        limit: int = 100,
        tool_name: str | None = None,
        task_id: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(300, limit))
        clauses: list[str] = []
        params: list[Any] = []
        if tool_name and tool_name.strip():
            clauses.append("tool_name = ?")
            params.append(tool_name.strip())
        if task_id and task_id.strip():
            clauses.append("task_id = ?")
            params.append(task_id.strip())
        if status and status.strip():
            clauses.append("status = ?")
            params.append(status.strip().lower())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(safe_limit)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM tool_invocations
                {where_sql}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [self._format_tool_invocation(r) for r in rows]

    # --- Tasks & Task Steps (F5) ---

    def create_task(self, task: Mapping[str, Any]) -> dict[str, Any]:
        task_id = str(task.get("id") or uuid.uuid4())
        now = str(task.get("created_at") or utc_now_iso())
        row = {
            "id": task_id,
            "title": redact_secrets(str(task["title"]))[:200],
            "goal": redact_secrets(str(task["goal"]))[:4000],
            "status": str(task.get("status") or "pending").strip().lower(),
            "priority": str(task.get("priority") or "medium").strip().lower(),
            "origin": str(task.get("origin") or "user").strip().lower(),
            "conversation_id": task.get("conversation_id"),
            "budget_json": json.dumps(dict(task.get("budget") or {}), ensure_ascii=False),
            "tainted": 1 if task.get("tainted") else 0,
            "checkpoint_json": json.dumps(task["checkpoint"], ensure_ascii=False) if task.get("checkpoint") is not None else None,
            "result_summary": redact_secrets(str(task["result_summary"]))[:2000] if task.get("result_summary") else None,
            "error": redact_secrets(str(task["error"]))[:1000] if task.get("error") else None,
            "created_at": now,
            "updated_at": now,
            "finished_at": task.get("finished_at"),
        }
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tasks
                    (id, title, goal, status, priority, origin, conversation_id,
                     budget_json, tainted, checkpoint_json, result_summary, error,
                     created_at, updated_at, finished_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["title"],
                    row["goal"],
                    row["status"],
                    row["priority"],
                    row["origin"],
                    row["conversation_id"],
                    row["budget_json"],
                    row["tainted"],
                    row["checkpoint_json"],
                    row["result_summary"],
                    row["error"],
                    row["created_at"],
                    row["updated_at"],
                    row["finished_at"],
                ),
            )
            self._conn.commit()
        return self._format_task_row(row)

    @staticmethod
    def _format_task_row(row: Mapping[str, Any] | sqlite3.Row) -> dict[str, Any]:
        def _safe_json(val: Any, fallback: Any) -> Any:
            if not isinstance(val, str):
                return fallback
            try:
                return json.loads(val)
            except (TypeError, json.JSONDecodeError):
                return fallback

        return {
            "id": row["id"],
            "title": row["title"],
            "goal": row["goal"],
            "status": row["status"],
            "priority": row["priority"],
            "origin": row["origin"],
            "conversation_id": row["conversation_id"],
            "budget": _safe_json(row["budget_json"], {}),
            "tainted": bool(row["tainted"]),
            "checkpoint": _safe_json(row["checkpoint_json"], None),
            "result_summary": row["result_summary"],
            "error": row["error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "finished_at": row["finished_at"],
        }

    def update_task(self, task_id: str, **updates: Any) -> dict[str, Any] | None:
        allowed_fields = {
            "status",
            "priority",
            "tainted",
            "result_summary",
            "error",
            "finished_at",
        }
        sets: list[str] = ["updated_at = ?"]
        params: list[Any] = [utc_now_iso()]
        for key, value in updates.items():
            if key == "checkpoint":
                sets.append("checkpoint_json = ?")
                params.append(json.dumps(value, ensure_ascii=False) if value is not None else None)
            elif key == "budget":
                sets.append("budget_json = ?")
                params.append(json.dumps(dict(value or {}), ensure_ascii=False))
            elif key in allowed_fields:
                if key == "tainted":
                    sets.append("tainted = ?")
                    params.append(1 if value else 0)
                elif key in {"result_summary", "error"} and isinstance(value, str):
                    sets.append(f"{key} = ?")
                    params.append(redact_secrets(value)[:2000])
                else:
                    sets.append(f"{key} = ?")
                    params.append(value)
        params.append(task_id)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?",
                tuple(params),
            )
            self._conn.commit()
            if int(cur.rowcount or 0) == 0:
                return None
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._format_task_row(row) if row is not None else None

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._format_task_row(row) if row is not None else None

    def list_tasks(self, *, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(300, limit))
        with self._lock:
            if status and status.strip():
                rows = self._conn.execute(
                    "SELECT * FROM tasks WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                    (status.strip().lower(), safe_limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM tasks ORDER BY updated_at DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
        return [self._format_task_row(r) for r in rows]

    def insert_task_step(self, step: Mapping[str, Any]) -> dict[str, Any]:
        step_id = str(step.get("id") or uuid.uuid4())
        safe_args = _redact_metadata(dict(step.get("args") or {}))
        row = {
            "id": step_id,
            "task_id": str(step["task_id"]),
            "seq": int(step["seq"]),
            "agent_id": str(step["agent_id"]).strip(),
            "description": redact_secrets(str(step["description"]))[:600],
            "status": str(step.get("status") or "pending").strip().lower(),
            "input_ref": step.get("input_ref"),
            "output_summary": redact_secrets(str(step["output_summary"]))[:2000] if step.get("output_summary") else None,
            "depends_on_json": json.dumps(list(step.get("depends_on") or []), ensure_ascii=False),
            "attempts": int(step.get("attempts") or 0),
            "max_retries": int(step.get("max_retries") or 1),
            "tainted": 1 if step.get("tainted") else 0,
            "idempotent": 1 if step.get("idempotent", True) else 0,
            "tool_name": step.get("tool_name"),
            "args_json": json.dumps(safe_args, ensure_ascii=False),
            "approval_id": step.get("approval_id"),
            "error": redact_secrets(str(step["error"]))[:800] if step.get("error") else None,
            "model_used": str(step["model_used"])[:120] if step.get("model_used") else None,
            "reasoning_note": redact_secrets(str(step["reasoning_note"]))[:500] if step.get("reasoning_note") else None,
            "verification_status": str(step["verification_status"])[:40] if step.get("verification_status") else None,
            "correction_cycle": int(step.get("correction_cycle") or 0),
            "stage": str(step["stage"])[:60] if step.get("stage") else None,
            "evidence": redact_secrets(str(step["evidence"]))[:1200] if step.get("evidence") else None,
            "started_at": step.get("started_at"),
            "finished_at": step.get("finished_at"),
        }
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO task_steps
                    (id, task_id, seq, agent_id, description, status, input_ref,
                     output_summary, depends_on_json, attempts, max_retries,
                     tainted, idempotent, tool_name, args_json, approval_id,
                     error, model_used, reasoning_note, verification_status,
                     correction_cycle, stage, evidence, started_at, finished_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["task_id"],
                    row["seq"],
                    row["agent_id"],
                    row["description"],
                    row["status"],
                    row["input_ref"],
                    row["output_summary"],
                    row["depends_on_json"],
                    row["attempts"],
                    row["max_retries"],
                    row["tainted"],
                    row["idempotent"],
                    row["tool_name"],
                    row["args_json"],
                    row["approval_id"],
                    row["error"],
                    row["model_used"],
                    row["reasoning_note"],
                    row["verification_status"],
                    row["correction_cycle"],
                    row["stage"],
                    row["evidence"],
                    row["started_at"],
                    row["finished_at"],
                ),
            )
            self._conn.commit()
        return self._format_task_step_row(row)

    @staticmethod
    def _format_task_step_row(row: Mapping[str, Any] | sqlite3.Row) -> dict[str, Any]:
        def _safe_json(val: Any, fallback: Any) -> Any:
            if not isinstance(val, str):
                return fallback
            try:
                return json.loads(val)
            except (TypeError, json.JSONDecodeError):
                return fallback

        keys = set(row.keys()) if hasattr(row, "keys") else set()
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "seq": int(row["seq"]),
            "agent_id": row["agent_id"],
            "description": row["description"],
            "status": row["status"],
            "input_ref": row["input_ref"],
            "output_summary": row["output_summary"],
            "depends_on": _safe_json(row["depends_on_json"], []),
            "attempts": int(row["attempts"]),
            "max_retries": int(row["max_retries"]),
            "tainted": bool(row["tainted"]),
            "idempotent": bool(row["idempotent"]),
            "tool_name": row["tool_name"],
            "args": _safe_json(row["args_json"], {}),
            "approval_id": row["approval_id"],
            "error": row["error"],
            "model_used": row["model_used"] if "model_used" in keys else None,
            "reasoning_note": row["reasoning_note"] if "reasoning_note" in keys else None,
            "verification_status": row["verification_status"] if "verification_status" in keys else None,
            "correction_cycle": int(row["correction_cycle"] or 0) if "correction_cycle" in keys else 0,
            "stage": row["stage"] if "stage" in keys else None,
            "evidence": row["evidence"] if "evidence" in keys else None,
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
        }

    def update_task_step(self, step_id: str, **updates: Any) -> dict[str, Any] | None:
        allowed_fields = {
            "status",
            "output_summary",
            "attempts",
            "tainted",
            "approval_id",
            "error",
            "model_used",
            "reasoning_note",
            "verification_status",
            "correction_cycle",
            "stage",
            "evidence",
            "started_at",
            "finished_at",
        }
        sets: list[str] = []
        params: list[Any] = []
        for key, value in updates.items():
            if key not in allowed_fields:
                continue
            if key == "tainted":
                sets.append("tainted = ?")
                params.append(1 if value else 0)
            elif key in {"output_summary", "error", "reasoning_note", "evidence"} and isinstance(value, str):
                sets.append(f"{key} = ?")
                params.append(redact_secrets(value)[:2000])
            elif key == "stage" and isinstance(value, str):
                sets.append("stage = ?")
                params.append(value.strip()[:60])
            else:
                sets.append(f"{key} = ?")
                params.append(value)
        if not sets:
            return None
        params.append(step_id)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE task_steps SET {', '.join(sets)} WHERE id = ?",
                tuple(params),
            )
            self._conn.commit()
            if int(cur.rowcount or 0) == 0:
                return None
            row = self._conn.execute("SELECT * FROM task_steps WHERE id = ?", (step_id,)).fetchone()
        return self._format_task_step_row(row) if row is not None else None

    def list_task_steps(self, task_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM task_steps WHERE task_id = ? ORDER BY seq ASC",
                (task_id,),
            ).fetchall()
        return [self._format_task_step_row(r) for r in rows]

    def list_agent_step_history(self, *, agent_id: str | None = None, limit: int = 80) -> list[dict[str, Any]]:
        safe_limit = max(1, min(300, limit))
        with self._lock:
            if agent_id and agent_id.strip():
                rows = self._conn.execute(
                    """
                    SELECT s.*, t.title AS task_title, t.status AS task_status
                    FROM task_steps s
                    JOIN tasks t ON t.id = s.task_id
                    WHERE s.agent_id = ?
                    ORDER BY COALESCE(s.finished_at, s.started_at, t.updated_at) DESC
                    LIMIT ?
                    """,
                    (agent_id.strip(), safe_limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT s.*, t.title AS task_title, t.status AS task_status
                    FROM task_steps s
                    JOIN tasks t ON t.id = s.task_id
                    ORDER BY COALESCE(s.finished_at, s.started_at, t.updated_at) DESC
                    LIMIT ?
                    """,
                    (safe_limit,),
                ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = self._format_task_step_row(r)
            item["task_title"] = r["task_title"]
            item["task_status"] = r["task_status"]
            out.append(item)
        return out

    def insert_agent_message(self, msg: Mapping[str, Any]) -> dict[str, Any]:
        msg_id = str(msg.get("id") or uuid.uuid4())
        now = str(msg.get("created_at") or utc_now_iso())
        safe_payload = _redact_metadata(dict(msg.get("payload") or {}))
        row = {
            "id": msg_id,
            "task_id": str(msg["task_id"]),
            "step_id": msg.get("step_id"),
            "from_agent": str(msg["from_agent"]).strip(),
            "to_agent": str(msg["to_agent"]).strip(),
            "message_type": str(msg.get("message_type") or "handoff").strip().lower(),
            "summary": redact_secrets(str(msg["summary"]))[:800],
            "payload_json": json.dumps(safe_payload, ensure_ascii=False),
            "tainted": 1 if msg.get("tainted") else 0,
            "created_at": now,
        }
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO agent_messages
                    (id, task_id, step_id, from_agent, to_agent, message_type,
                     summary, payload_json, tainted, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["task_id"],
                    row["step_id"],
                    row["from_agent"],
                    row["to_agent"],
                    row["message_type"],
                    row["summary"],
                    row["payload_json"],
                    row["tainted"],
                    row["created_at"],
                ),
            )
            self._conn.commit()
        return self._format_agent_message(row)

    @staticmethod
    def _format_agent_message(row: Mapping[str, Any] | sqlite3.Row) -> dict[str, Any]:
        raw = row["payload_json"]
        try:
            payload = json.loads(raw) if isinstance(raw, str) else {}
        except (TypeError, json.JSONDecodeError):
            payload = {}
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "step_id": row["step_id"],
            "from_agent": row["from_agent"],
            "to_agent": row["to_agent"],
            "message_type": row["message_type"],
            "summary": row["summary"],
            "payload": payload if isinstance(payload, dict) else {},
            "tainted": bool(row["tainted"]),
            "created_at": row["created_at"],
        }

    def list_agent_messages(self, *, task_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(300, limit))
        with self._lock:
            if task_id and task_id.strip():
                rows = self._conn.execute(
                    "SELECT * FROM agent_messages WHERE task_id = ? ORDER BY created_at ASC LIMIT ?",
                    (task_id.strip(), safe_limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM agent_messages ORDER BY created_at DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
        return [self._format_agent_message(r) for r in rows]

    # --- Proactive Events (F6) ---

    def insert_proactive_event(self, event: Mapping[str, Any]) -> dict[str, Any]:
        ev_id = str(event.get("id") or uuid.uuid4())
        now = str(event.get("created_at") or utc_now_iso())
        safe_meta = _redact_metadata(dict(event.get("metadata") or {}))
        row = {
            "id": ev_id,
            "category": str(event.get("category") or "info").strip().lower(),
            "title": redact_secrets(str(event["title"]))[:200],
            "message": redact_secrets(str(event["message"]))[:1000],
            "reason": redact_secrets(str(event.get("reason") or "Evento locale"))[:400],
            "severity": str(event.get("severity") or "info").strip().lower(),
            "status": str(event.get("status") or "unread").strip().lower(),
            "source": str(event.get("source") or "system").strip().lower(),
            "task_id": event.get("task_id"),
            "metadata_json": json.dumps(safe_meta, ensure_ascii=False),
            "created_at": now,
            "read_at": event.get("read_at"),
        }
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO proactive_events
                    (id, category, title, message, reason, severity, status,
                     source, task_id, metadata_json, created_at, read_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["category"],
                    row["title"],
                    row["message"],
                    row["reason"],
                    row["severity"],
                    row["status"],
                    row["source"],
                    row["task_id"],
                    row["metadata_json"],
                    row["created_at"],
                    row["read_at"],
                ),
            )
            self._conn.commit()
        return self._format_proactive_event(row)

    @staticmethod
    def _format_proactive_event(row: Mapping[str, Any] | sqlite3.Row) -> dict[str, Any]:
        raw = row["metadata_json"]
        try:
            meta = json.loads(raw) if isinstance(raw, str) else {}
        except (TypeError, json.JSONDecodeError):
            meta = {}
        return {
            "id": row["id"],
            "category": row["category"],
            "title": row["title"],
            "message": row["message"],
            "reason": row["reason"],
            "severity": row["severity"],
            "status": row["status"],
            "source": row["source"],
            "task_id": row["task_id"],
            "metadata": meta if isinstance(meta, dict) else {},
            "created_at": row["created_at"],
            "read_at": row["read_at"],
        }

    def list_proactive_events(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(200, limit))
        with self._lock:
            if status and status.strip():
                rows = self._conn.execute(
                    "SELECT * FROM proactive_events WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status.strip().lower(), safe_limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM proactive_events ORDER BY created_at DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
        return [self._format_proactive_event(r) for r in rows]

    def mark_proactive_event_status(self, event_id: str, status: str) -> dict[str, Any] | None:
        now = utc_now_iso() if status in {"read", "dismissed"} else None
        with self._lock:
            cur = self._conn.execute(
                "UPDATE proactive_events SET status = ?, read_at = COALESCE(?, read_at) WHERE id = ?",
                (status.strip().lower(), now, event_id),
            )
            self._conn.commit()
            if int(cur.rowcount or 0) == 0:
                return None
            row = self._conn.execute("SELECT * FROM proactive_events WHERE id = ?", (event_id,)).fetchone()
        return self._format_proactive_event(row) if row is not None else None

    # --- Scheduled Items: timers, reminders, download watchers (v0.5.0) ---

    @staticmethod
    def _format_scheduled_item(row: Mapping[str, Any] | sqlite3.Row) -> dict[str, Any]:
        raw = row["metadata_json"]
        try:
            meta = json.loads(raw) if isinstance(raw, str) else {}
        except (TypeError, json.JSONDecodeError):
            meta = {}
        return {
            "id": row["id"],
            "kind": row["kind"],
            "title": row["title"],
            "message": row["message"],
            "status": row["status"],
            "due_at": row["due_at"],
            "target_ref": row["target_ref"],
            "metadata": meta if isinstance(meta, dict) else {},
            "created_at": row["created_at"],
            "triggered_at": row["triggered_at"],
        }

    def insert_scheduled_item(self, item: Mapping[str, Any]) -> dict[str, Any]:
        item_id = str(item.get("id") or uuid.uuid4())
        now = str(item.get("created_at") or utc_now_iso())
        safe_meta = _redact_metadata(dict(item.get("metadata") or {}))
        row = {
            "id": item_id,
            "kind": str(item.get("kind") or "reminder").strip().lower(),
            "title": redact_secrets(str(item["title"]))[:200],
            "message": redact_secrets(str(item.get("message") or ""))[:1000],
            "status": str(item.get("status") or "scheduled").strip().lower(),
            "due_at": item.get("due_at"),
            "target_ref": redact_secrets(str(item["target_ref"]))[:400] if item.get("target_ref") else None,
            "metadata_json": json.dumps(safe_meta, ensure_ascii=False),
            "created_at": now,
            "triggered_at": item.get("triggered_at"),
        }
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO scheduled_items
                    (id, kind, title, message, status, due_at, target_ref, metadata_json, created_at, triggered_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["kind"],
                    row["title"],
                    row["message"],
                    row["status"],
                    row["due_at"],
                    row["target_ref"],
                    row["metadata_json"],
                    row["created_at"],
                    row["triggered_at"],
                ),
            )
            self._conn.commit()
        return self._format_scheduled_item(row)

    def list_scheduled_items(self, *, status: str | None = None, kind: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(300, limit))
        clauses: list[str] = []
        params: list[Any] = []
        if status and status.strip():
            clauses.append("status = ?")
            params.append(status.strip().lower())
        if kind and kind.strip():
            clauses.append("kind = ?")
            params.append(kind.strip().lower())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(safe_limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM scheduled_items {where_sql} ORDER BY COALESCE(due_at, created_at) ASC LIMIT ?",
                tuple(params),
            ).fetchall()
        return [self._format_scheduled_item(r) for r in rows]

    def update_scheduled_item(
        self,
        item_id: str,
        *,
        status: str | None = None,
        triggered_at: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        sets: list[str] = []
        params: list[Any] = []
        if status is not None:
            sets.append("status = ?")
            params.append(status.strip().lower())
        if triggered_at is not None:
            sets.append("triggered_at = ?")
            params.append(triggered_at)
        if metadata is not None:
            sets.append("metadata_json = ?")
            params.append(json.dumps(_redact_metadata(dict(metadata)), ensure_ascii=False))
        if not sets:
            return None
        params.append(item_id)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE scheduled_items SET {', '.join(sets)} WHERE id = ?",
                tuple(params),
            )
            self._conn.commit()
            if int(cur.rowcount or 0) == 0:
                return None
            row = self._conn.execute("SELECT * FROM scheduled_items WHERE id = ?", (item_id,)).fetchone()
        return self._format_scheduled_item(row) if row is not None else None

    def list_runtime_sessions(self, *, limit: int = 20) -> list[dict[str, Any]]:
        safe_limit = max(1, min(100, limit))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, instance_id, app_version, runtime_mode, started_at, ended_at, status, exit_reason
                FROM runtime_sessions
                ORDER BY started_at DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            def _count(table: str) -> int:
                row = self._conn.execute(f"SELECT COUNT(*) AS cnt FROM {table}").fetchone()
                return int(row["cnt"]) if row else 0

            backups = list(self._backup_dir.glob("*.db")) if self._backup_dir.is_dir() else []
            return {
                "enabled": True,
                "db_path": str(self._db_path),
                "schema_version": self._schema_version,
                "expected_schema_version": OPERATIONS_SCHEMA_VERSION,
                "integrity_ok": self.integrity_check(),
                "runtime_sessions": _count("runtime_sessions"),
                "tasks": _count("tasks"),
                "task_steps": _count("task_steps"),
                "tool_invocations": _count("tool_invocations"),
                "audit_events": _count("audit_events"),
                "permission_policies": _count("permission_policies"),
                "permission_grants": _count("permission_grants"),
                "approvals": _count("approvals"),
                "routing_history": _count("routing_history"),
                "proactive_events": _count("proactive_events"),
                "scheduled_items": _count("scheduled_items"),
                "agent_messages": _count("agent_messages"),
                "backup_count": len(backups),
            }

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass


class NoOpOperationsStore:
    """Fallback esplicito quando ``JARVIS_DATA_DIR`` non è configurata (es. test senza disco)."""

    @property
    def enabled(self) -> bool:
        return False

    @property
    def db_path(self) -> Path | None:
        return None

    @property
    def schema_version(self) -> int:
        return 0

    def integrity_check(self) -> bool:
        return True

    def create_backup(self, label: str = "manual") -> Path | None:
        return None

    def mark_unclean_sessions_interrupted(self, *, current_instance_id: str) -> int:
        return 0

    def start_session(self, *, instance_id: str, app_version: str, runtime_mode: str) -> str:
        return ""

    def end_session(self, session_row_id: str, *, status: str = "stopped", exit_reason: str = "graceful_shutdown") -> None:
        return None

    def record_audit_event(
        self,
        *,
        event_type: str,
        outcome: str,
        actor: str = "backend",
        severity: str = "info",
        task_id: str | None = None,
        target_summary: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> str:
        return ""

    def list_audit_events(self, *, limit: int = 50, event_type: str | None = None) -> list[dict[str, Any]]:
        return []

    def list_runtime_sessions(self, *, limit: int = 20) -> list[dict[str, Any]]:
        return []

    def record_tool_invocation(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        return dict(entry)

    def list_tool_invocations(self, *, limit: int = 100, tool_name: str | None = None, task_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        return []

    def create_task(self, task: Mapping[str, Any]) -> dict[str, Any]:
        return dict(task)

    def update_task(self, task_id: str, **updates: Any) -> dict[str, Any] | None:
        return None

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        return None

    def list_tasks(self, *, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        return []

    def insert_task_step(self, step: Mapping[str, Any]) -> dict[str, Any]:
        return dict(step)

    def update_task_step(self, step_id: str, **updates: Any) -> dict[str, Any] | None:
        return None

    def list_task_steps(self, task_id: str) -> list[dict[str, Any]]:
        return []

    def list_agent_step_history(self, *, agent_id: str | None = None, limit: int = 80) -> list[dict[str, Any]]:
        return []

    def insert_agent_message(self, msg: Mapping[str, Any]) -> dict[str, Any]:
        return dict(msg)

    def list_agent_messages(self, *, task_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        return []

    def insert_proactive_event(self, event: Mapping[str, Any]) -> dict[str, Any]:
        return dict(event)

    def list_proactive_events(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return []

    def mark_proactive_event_status(self, event_id: str, status: str) -> dict[str, Any] | None:
        return None

    def insert_scheduled_item(self, item: Mapping[str, Any]) -> dict[str, Any]:
        return dict(item)

    def list_scheduled_items(self, *, status: str | None = None, kind: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        return []

    def update_scheduled_item(
        self,
        item_id: str,
        *,
        status: str | None = None,
        triggered_at: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        return None

    def stats(self) -> dict[str, Any]:
        return {
            "enabled": False,
            "db_path": None,
            "schema_version": 0,
            "expected_schema_version": OPERATIONS_SCHEMA_VERSION,
            "integrity_ok": True,
            "runtime_sessions": 0,
            "tasks": 0,
            "task_steps": 0,
            "tool_invocations": 0,
            "audit_events": 0,
            "routing_history": 0,
            "proactive_events": 0,
            "backup_count": 0,
        }

    def close(self) -> None:
        return None
