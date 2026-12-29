"""Schema SQLite versionato e migrazioni non distruttive per ``operations.db``.

``operations.db`` è rigorosamente separato da ``memory.db`` e ``conversations.db``.
Conserva:
- sessioni runtime del backend (senza alcun token di sicurezza),
- struttura operativa per task, step, invocazioni tool, policy/grant/approvazioni,
- audit trail append-only degli eventi di sicurezza,
- storico tecnico del Model Router ed eventi proattivi.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

OPERATIONS_SCHEMA_VERSION = 5


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def configure_operations_connection(conn: sqlite3.Connection) -> None:
    """Configura pragmi sicuri e consistenti per persistenza locale su Windows e Linux."""
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")


def backup_operations_db(
    conn: sqlite3.Connection,
    *,
    db_path: Path | None,
    label: str = "pre_migration",
    backup_dir: Path | None = None,
) -> Path | None:
    """Crea un backup consistente di ``operations.db`` tramite Online Backup API SQLite."""
    if db_path is None:
        return None
    target_dir = backup_dir if backup_dir is not None else (db_path.parent / "backups")
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        safe_label = "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in label)[:40]
        target = target_dir / f"{db_path.stem}_{stamp}_{safe_label or 'backup'}.db"
        dest_conn = sqlite3.connect(str(target))
        try:
            conn.backup(dest_conn)
        finally:
            dest_conn.close()
        return target
    except (OSError, sqlite3.Error):
        return None


def _has_existing_tables(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM sqlite_master WHERE type = 'table' AND name != 'schema_migrations'"
    ).fetchone()
    return int(row["cnt"] if isinstance(row, sqlite3.Row) else row[0]) > 0


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(row["name"] if isinstance(row, sqlite3.Row) else row[1]) for row in rows}


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    if column not in _table_columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def apply_operations_migrations(
    conn: sqlite3.Connection,
    *,
    db_path: Path | None = None,
    backup_dir: Path | None = None,
) -> int:
    """Applica tutte le migrazioni mancanti a ``operations.db`` e restituisce la versione attiva."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL,
            description TEXT NOT NULL
        )
        """
    )
    applied = {
        int(row["version"] if isinstance(row, sqlite3.Row) else row[0])
        for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }

    if 1 not in applied:
        if _has_existing_tables(conn):
            backup_operations_db(
                conn, db_path=db_path, label="pre_ops_v1", backup_dir=backup_dir
            )
        _apply_v1_operations_schema(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at, description) VALUES (?, ?, ?)",
            (1, utc_now_iso(), "Schema iniziale operations.db (JARVIS v0.4.0 F1)"),
        )
        conn.commit()

    if 2 not in applied:
        if _has_existing_tables(conn):
            backup_operations_db(
                conn, db_path=db_path, label="pre_ops_v2", backup_dir=backup_dir
            )
        _apply_v2_f2_security_schema(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at, description) VALUES (?, ?, ?)",
            (2, utc_now_iso(), "Estensioni F2: audit append-only trigger, grant/policy/approvals completi"),
        )
        conn.commit()

    if 3 not in applied:
        if _has_existing_tables(conn):
            backup_operations_db(
                conn, db_path=db_path, label="pre_ops_v3", backup_dir=backup_dir
            )
        _apply_v3_f3_f6_schema(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at, description) VALUES (?, ?, ?)",
            (3, utc_now_iso(), "Estensioni F3-F6: tool_invocations, task_steps, proactive_events"),
        )
        conn.commit()

    if 4 not in applied:
        if _has_existing_tables(conn):
            backup_operations_db(
                conn, db_path=db_path, label="pre_ops_v4", backup_dir=backup_dir
            )
        _apply_v4_agent_orchestration_schema(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at, description) VALUES (?, ?, ?)",
            (4, utc_now_iso(), "Estensioni v0.4.3: agent_messages, model_used, verification_status, correction_cycle"),
        )
        conn.commit()

    if 5 not in applied:
        if _has_existing_tables(conn):
            backup_operations_db(
                conn, db_path=db_path, label="pre_ops_v5", backup_dir=backup_dir
            )
        _apply_v5_monitoring_schema(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at, description) VALUES (?, ?, ?)",
            (5, utc_now_iso(), "Estensioni v0.5.0: scheduled_items (timer/promemoria/download watcher) e stage/evidence su task_steps"),
        )
        conn.commit()

    latest_row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
    return int(latest_row["v"] if isinstance(latest_row, sqlite3.Row) else latest_row[0] or 0)


def _apply_v5_monitoring_schema(conn: sqlite3.Connection) -> None:
    """Migrazione v5 non distruttiva per timer/promemoria persistenti, monitoraggio download e stage/evidence."""
    _ensure_column(conn, "task_steps", "stage", "TEXT")
    _ensure_column(conn, "task_steps", "evidence", "TEXT")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS scheduled_items (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('timer', 'reminder', 'download_watch', 'task_monitor')),
            title TEXT NOT NULL,
            message TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled', 'triggered', 'cancelled', 'completed')),
            due_at TEXT,
            target_ref TEXT,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            triggered_at TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_scheduled_items_status_due
            ON scheduled_items(status, due_at ASC);
        """
    )


def _apply_v4_agent_orchestration_schema(conn: sqlite3.Connection) -> None:
    """Migrazione v4 non distruttiva per orchestrazione multi-agente v0.4.3."""
    _ensure_column(conn, "task_steps", "model_used", "TEXT")
    _ensure_column(conn, "task_steps", "reasoning_note", "TEXT")
    _ensure_column(conn, "task_steps", "verification_status", "TEXT")
    _ensure_column(conn, "task_steps", "correction_cycle", "INTEGER NOT NULL DEFAULT 0")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS agent_messages (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            step_id TEXT,
            from_agent TEXT NOT NULL,
            to_agent TEXT NOT NULL,
            message_type TEXT NOT NULL,
            summary TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            tainted INTEGER NOT NULL DEFAULT 0 CHECK (tainted IN (0, 1)),
            created_at TEXT NOT NULL,
            FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_agent_messages_task_created
            ON agent_messages(task_id, created_at ASC);
        CREATE INDEX IF NOT EXISTS idx_agent_messages_agents
            ON agent_messages(from_agent, to_agent, created_at DESC);
        """
    )


def _apply_v3_f3_f6_schema(conn: sqlite3.Connection) -> None:
    """Estende in modo non distruttivo tool_invocations, task_steps e proactive_events per F3-F6."""
    _ensure_column(conn, "tool_invocations", "error", "TEXT")
    _ensure_column(conn, "tool_invocations", "tainted", "INTEGER NOT NULL DEFAULT 0 CHECK (tainted IN (0, 1))")
    _ensure_column(conn, "tool_invocations", "result_json", "TEXT")
    _ensure_column(conn, "tool_invocations", "canonical_path", "TEXT")
    _ensure_column(conn, "tool_invocations", "cancelled", "INTEGER NOT NULL DEFAULT 0 CHECK (cancelled IN (0, 1))")

    _ensure_column(conn, "task_steps", "error", "TEXT")
    _ensure_column(conn, "task_steps", "max_retries", "INTEGER NOT NULL DEFAULT 1")
    _ensure_column(conn, "task_steps", "tainted", "INTEGER NOT NULL DEFAULT 0 CHECK (tainted IN (0, 1))")
    _ensure_column(conn, "task_steps", "idempotent", "INTEGER NOT NULL DEFAULT 1 CHECK (idempotent IN (0, 1))")
    _ensure_column(conn, "task_steps", "tool_name", "TEXT")
    _ensure_column(conn, "task_steps", "args_json", "TEXT NOT NULL DEFAULT '{}'")
    _ensure_column(conn, "task_steps", "approval_id", "TEXT")

    _ensure_column(conn, "proactive_events", "source", "TEXT NOT NULL DEFAULT 'system'")
    _ensure_column(conn, "proactive_events", "metadata_json", "TEXT NOT NULL DEFAULT '{}'")
    _ensure_column(conn, "proactive_events", "task_id", "TEXT")

    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_tool_invocations_created
            ON tool_invocations(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_task_steps_status
            ON task_steps(status);
        CREATE INDEX IF NOT EXISTS idx_proactive_events_category
            ON proactive_events(category, created_at DESC);
        """
    )


def _apply_v2_f2_security_schema(conn: sqlite3.Connection) -> None:
    """Estende in modo non distruttivo le tabelle F1 per Permission Manager e Audit append-only."""
    _ensure_column(conn, "permission_policies", "requires_confirmation", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "permission_policies", "rate_limit_per_min", "INTEGER NOT NULL DEFAULT 60")
    _ensure_column(conn, "permission_policies", "description", "TEXT NOT NULL DEFAULT ''")

    _ensure_column(conn, "permission_grants", "granted_by", "TEXT NOT NULL DEFAULT 'user_ui'")
    _ensure_column(conn, "permission_grants", "note", "TEXT")
    _ensure_column(conn, "permission_grants", "max_uses", "INTEGER")
    _ensure_column(conn, "permission_grants", "uses_count", "INTEGER NOT NULL DEFAULT 0")

    _ensure_column(conn, "approvals", "scope", "TEXT NOT NULL DEFAULT 'system'")
    _ensure_column(conn, "approvals", "operation_key", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "approvals", "args_redacted_json", "TEXT NOT NULL DEFAULT '{}'")
    _ensure_column(conn, "approvals", "decided_by", "TEXT")
    _ensure_column(conn, "approvals", "approval_channel", "TEXT")
    _ensure_column(conn, "approvals", "decision_note", "TEXT")
    _ensure_column(conn, "approvals", "consumed_at", "TEXT")

    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_audit_events_severity
            ON audit_events(severity, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_audit_events_actor
            ON audit_events(actor, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_approvals_expires
            ON approvals(status, expires_at);
        CREATE INDEX IF NOT EXISTS idx_permission_grants_active
            ON permission_grants(revoked_at, expires_at);

        CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_update
        BEFORE UPDATE ON audit_events
        BEGIN
            SELECT RAISE(ABORT, 'audit_events is append-only');
        END;

        CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_delete
        BEFORE DELETE ON audit_events
        BEGIN
            SELECT RAISE(ABORT, 'audit_events is append-only');
        END;
        """
    )


def _apply_v1_operations_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS runtime_sessions (
            id TEXT PRIMARY KEY,
            instance_id TEXT NOT NULL,
            app_version TEXT NOT NULL,
            runtime_mode TEXT NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            status TEXT NOT NULL,
            exit_reason TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_runtime_sessions_started
            ON runtime_sessions(started_at DESC);
        CREATE INDEX IF NOT EXISTS idx_runtime_sessions_status
            ON runtime_sessions(status);

        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            goal TEXT NOT NULL,
            status TEXT NOT NULL,
            priority TEXT NOT NULL DEFAULT 'medium',
            origin TEXT NOT NULL DEFAULT 'user',
            conversation_id TEXT,
            budget_json TEXT NOT NULL DEFAULT '{}',
            tainted INTEGER NOT NULL DEFAULT 0 CHECK (tainted IN (0, 1)),
            checkpoint_json TEXT,
            result_summary TEXT,
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            finished_at TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_tasks_status_updated
            ON tasks(status, updated_at DESC);

        CREATE TABLE IF NOT EXISTS task_steps (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            agent_id TEXT NOT NULL,
            description TEXT NOT NULL,
            status TEXT NOT NULL,
            input_ref TEXT,
            output_summary TEXT,
            depends_on_json TEXT NOT NULL DEFAULT '[]',
            attempts INTEGER NOT NULL DEFAULT 0,
            started_at TEXT,
            finished_at TEXT,
            FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_task_steps_task_seq
            ON task_steps(task_id, seq ASC);

        CREATE TABLE IF NOT EXISTS tool_invocations (
            id TEXT PRIMARY KEY,
            task_id TEXT,
            step_id TEXT,
            agent_id TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            risk_level TEXT NOT NULL,
            args_redacted_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL,
            output_summary TEXT,
            duration_ms INTEGER,
            approval_id TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL,
            FOREIGN KEY (step_id) REFERENCES task_steps(id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_tool_invocations_task_created
            ON tool_invocations(task_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_tool_invocations_tool_status
            ON tool_invocations(tool_name, status);

        CREATE TABLE IF NOT EXISTS permission_policies (
            id TEXT PRIMARY KEY,
            scope TEXT NOT NULL,
            agent_id TEXT,
            risk_level TEXT NOT NULL,
            decision TEXT NOT NULL,
            allowlist_json TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL,
            UNIQUE(scope, agent_id)
        );

        CREATE TABLE IF NOT EXISTS permission_grants (
            id TEXT PRIMARY KEY,
            scope TEXT NOT NULL,
            target_pattern TEXT NOT NULL,
            agent_id TEXT,
            risk_level TEXT NOT NULL CHECK (risk_level IN ('low', 'medium')),
            decision TEXT NOT NULL,
            session_id TEXT,
            expires_at TEXT,
            revoked_at TEXT,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_permission_grants_scope
            ON permission_grants(scope, revoked_at);

        CREATE TABLE IF NOT EXISTS approvals (
            id TEXT PRIMARY KEY,
            task_id TEXT,
            agent_id TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            risk_level TEXT NOT NULL,
            target_summary TEXT NOT NULL,
            diff_preview TEXT,
            reason TEXT NOT NULL,
            tainted INTEGER NOT NULL DEFAULT 0 CHECK (tainted IN (0, 1)),
            status TEXT NOT NULL,
            decision TEXT,
            decided_at TEXT,
            expires_at TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_approvals_status_created
            ON approvals(status, created_at DESC);

        CREATE TABLE IF NOT EXISTS audit_events (
            id TEXT PRIMARY KEY,
            event_type TEXT NOT NULL,
            severity TEXT NOT NULL DEFAULT 'info',
            actor TEXT NOT NULL,
            task_id TEXT,
            target_summary TEXT,
            outcome TEXT NOT NULL,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_audit_events_created
            ON audit_events(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_audit_events_type_outcome
            ON audit_events(event_type, outcome);

        CREATE TABLE IF NOT EXISTS routing_history (
            id TEXT PRIMARY KEY,
            timestamp TEXT NOT NULL,
            task_category TEXT NOT NULL,
            complexity REAL NOT NULL,
            input_mode TEXT NOT NULL,
            mode TEXT NOT NULL,
            selected_model TEXT NOT NULL,
            provider TEXT NOT NULL,
            selection_time_ms REAL NOT NULL,
            fallback_used INTEGER NOT NULL DEFAULT 0 CHECK (fallback_used IN (0, 1)),
            vram_available_gb REAL,
            ram_available_gb REAL,
            gpu_percent REAL,
            cpu_percent REAL
        );

        CREATE INDEX IF NOT EXISTS idx_routing_history_timestamp
            ON routing_history(timestamp DESC);

        CREATE TABLE IF NOT EXISTS proactive_events (
            id TEXT PRIMARY KEY,
            category TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            reason TEXT NOT NULL,
            severity TEXT NOT NULL DEFAULT 'info',
            status TEXT NOT NULL DEFAULT 'unread',
            created_at TEXT NOT NULL,
            read_at TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_proactive_events_status_created
            ON proactive_events(status, created_at DESC);
        """
    )
