"""Schema SQLite e migrazioni versionate per JARVIS Personal Memory (V4).

Supporta FTS5 (con tokenizer ``unicode61 remove_diacritics 2`` ideale per l'italiano)
e degrada in modo sicuro a ricerca ``LIKE`` nel caso raro di build SQLite senza FTS5.
"""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

MEMORY_SCHEMA_VERSION = 2
CONVERSATION_SCHEMA_VERSION = 2


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def backup_sqlite_before_migration(db_path: Path | None, label: str = "pre_migration") -> Path | None:
    """Crea un backup di sicurezza su disco prima di una migrazione non distruttiva."""
    if db_path is None or not db_path.is_file() or db_path.stat().st_size == 0:
        return None
    backup_dir = db_path.parent.parent / "memory" / "backups"
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        target = backup_dir / f"{db_path.stem}_{stamp}_{label}.db"
        shutil.copy2(db_path, target)
        return target
    except OSError:
        return None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(row["name"] if isinstance(row, sqlite3.Row) else row[1]) for row in rows}


def detect_fts5_support(conn: sqlite3.Connection) -> bool:
    """Verifica a runtime se SQLite supporta il modulo FTS5."""
    try:
        conn.execute("CREATE VIRTUAL TABLE temp._fts5_probe USING fts5(content)")
        conn.execute("DROP TABLE temp._fts5_probe")
        return True
    except sqlite3.OperationalError:
        return False


def configure_sqlite_connection(conn: sqlite3.Connection) -> None:
    """Configura pragmi sicuri per persistenza locale su Windows e Linux."""
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")


def apply_memory_migrations(conn: sqlite3.Connection, *, db_path: Path | None = None) -> bool:
    """Applica tutte le migrazioni mancanti al DB memoria. Restituisce True se FTS5 è attivo."""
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
        int(row["version"])
        for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }

    has_fts5 = detect_fts5_support(conn)

    if 1 not in applied:
        _apply_v1_memory_schema(conn, has_fts5=has_fts5)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at, description) VALUES (?, ?, ?)",
            (1, utc_now_iso(), "Schema iniziale Advanced Personal Memory V4"),
        )
        conn.commit()
    elif has_fts5:
        _ensure_fts5_objects(conn)
        conn.commit()

    if 2 not in applied:
        if 1 in applied:
            backup_sqlite_before_migration(db_path, label="pre_mem_v2")
        _apply_v2_memory_schema(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at, description) VALUES (?, ?, ?)",
            (2, utc_now_iso(), "Tracciamento estrazioni complete e segmentate (extraction_runs)"),
        )
        conn.commit()

    return has_fts5


def _apply_v1_memory_schema(conn: sqlite3.Connection, *, has_fts5: bool) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS memories (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            normalized_key TEXT NOT NULL,
            source TEXT NOT NULL,
            epistemic_status TEXT NOT NULL,
            confidence REAL NOT NULL CHECK (confidence >= 0.0 AND confidence <= 1.0),
            importance REAL NOT NULL DEFAULT 0.6 CHECK (importance >= 0.0 AND importance <= 1.0),
            sensitivity TEXT NOT NULL DEFAULT 'normal',
            status TEXT NOT NULL DEFAULT 'active',
            project_id TEXT,
            conversation_id TEXT,
            source_message_id TEXT,
            supersedes_id TEXT,
            superseded_by_id TEXT,
            valid_from TEXT,
            valid_until TEXT,
            event_date TEXT,
            tags_json TEXT NOT NULL DEFAULT '[]',
            access_count INTEGER NOT NULL DEFAULT 0,
            last_accessed_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_memories_kind_status
            ON memories(kind, status);
        CREATE INDEX IF NOT EXISTS idx_memories_normalized_key
            ON memories(normalized_key);
        CREATE INDEX IF NOT EXISTS idx_memories_project
            ON memories(project_id, status);
        CREATE INDEX IF NOT EXISTS idx_memories_conversation
            ON memories(conversation_id);
        CREATE INDEX IF NOT EXISTS idx_memories_updated
            ON memories(updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_memories_event_date
            ON memories(event_date);

        CREATE TABLE IF NOT EXISTS memory_links (
            id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL,
            target_id TEXT NOT NULL,
            relation TEXT NOT NULL,
            weight REAL NOT NULL DEFAULT 0.7 CHECK (weight >= 0.0 AND weight <= 1.0),
            reason TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(source_id, target_id, relation),
            FOREIGN KEY (source_id) REFERENCES memories(id) ON DELETE CASCADE,
            FOREIGN KEY (target_id) REFERENCES memories(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_memory_links_source ON memory_links(source_id);
        CREATE INDEX IF NOT EXISTS idx_memory_links_target ON memory_links(target_id);

        CREATE TABLE IF NOT EXISTS memory_embeddings (
            memory_id TEXT PRIMARY KEY,
            model TEXT NOT NULL,
            dimensions INTEGER NOT NULL,
            vector BLOB NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS memory_settings (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )

    if has_fts5:
        _ensure_fts5_objects(conn)


def _apply_v2_memory_schema(conn: sqlite3.Connection) -> None:
    """Aggiunge la tabella di audit delle estrazioni automatiche senza toccare i ricordi esistenti."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS extraction_runs (
            id TEXT PRIMARY KEY,
            message_id TEXT NOT NULL,
            conversation_id TEXT NOT NULL,
            status TEXT NOT NULL,
            chunks_total INTEGER NOT NULL DEFAULT 0,
            chunks_processed INTEGER NOT NULL DEFAULT 0,
            candidates_found INTEGER NOT NULL DEFAULT 0,
            memories_saved INTEGER NOT NULL DEFAULT 0,
            error_message TEXT,
            started_at TEXT NOT NULL,
            finished_at TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_extraction_runs_message
            ON extraction_runs(message_id, started_at DESC);
        CREATE INDEX IF NOT EXISTS idx_extraction_runs_status
            ON extraction_runs(status, started_at DESC);
        """
    )


def _ensure_fts5_objects(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
            memory_id UNINDEXED,
            title,
            content,
            tags,
            kind UNINDEXED,
            tokenize='unicode61 remove_diacritics 2'
        );

        CREATE TRIGGER IF NOT EXISTS trg_memories_ai
        AFTER INSERT ON memories
        BEGIN
            INSERT INTO memories_fts(memory_id, title, content, tags, kind)
            VALUES (new.id, new.title, new.content, new.tags_json, new.kind);
        END;

        CREATE TRIGGER IF NOT EXISTS trg_memories_ad
        AFTER DELETE ON memories
        BEGIN
            DELETE FROM memories_fts WHERE memory_id = old.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_memories_au
        AFTER UPDATE OF title, content, tags_json, kind ON memories
        BEGIN
            DELETE FROM memories_fts WHERE memory_id = old.id;
            INSERT INTO memories_fts(memory_id, title, content, tags, kind)
            VALUES (new.id, new.title, new.content, new.tags_json, new.kind);
        END;
        """
    )


def apply_conversation_migrations(conn: sqlite3.Connection, *, db_path: Path | None = None) -> bool:
    """Inizializza e migra il database separato della cronologia conversazionale."""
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
        int(row["version"])
        for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }
    has_fts5 = detect_fts5_support(conn)

    if 1 not in applied:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                project_id TEXT,
                summary TEXT,
                topics_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_conversations_updated
                ON conversations(updated_at DESC);

            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                provider TEXT,
                model TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_messages_conv_created
                ON messages(conversation_id, created_at ASC);
            """
        )
        if has_fts5:
            _ensure_conversations_fts5(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at, description) VALUES (?, ?, ?)",
            (1, utc_now_iso(), "Schema iniziale cronologia conversazionale persistente V4"),
        )
        conn.commit()
    elif has_fts5:
        _ensure_conversations_fts5(conn)
        conn.commit()

    if 2 not in applied:
        if 1 in applied:
            backup_sqlite_before_migration(db_path, label="pre_conv_v2")
        _apply_v2_conversation_schema(conn, has_fts5=has_fts5)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at, description) VALUES (?, ?, ?)",
            (2, utc_now_iso(), "Archivio completo con metadati, input_mode e coda estrazione"),
        )
        conn.commit()

    return has_fts5


def _apply_v2_conversation_schema(conn: sqlite3.Connection, *, has_fts5: bool) -> None:
    """Migrazione non distruttiva v2 per i messaggi esistenti."""
    cols = _table_columns(conn, "messages")
    additions: tuple[tuple[str, str], ...] = (
        ("input_mode", "TEXT NOT NULL DEFAULT 'text'"),
        ("seq", "INTEGER NOT NULL DEFAULT 0"),
        ("metadata_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("extraction_status", "TEXT NOT NULL DEFAULT 'pending'"),
        ("extraction_attempts", "INTEGER NOT NULL DEFAULT 0"),
        ("extraction_error", "TEXT"),
        ("extracted_count", "INTEGER NOT NULL DEFAULT 0"),
        ("extracted_at", "TEXT"),
    )
    for col_name, col_def in additions:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE messages ADD COLUMN {col_name} {col_def}")

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_extraction_status ON messages(extraction_status, created_at ASC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_conv_seq ON messages(conversation_id, seq ASC, created_at ASC)"
    )
    if has_fts5:
        _ensure_conversations_fts5(conn)


def _ensure_conversations_fts5(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            message_id UNINDEXED,
            conversation_id UNINDEXED,
            content,
            tokenize='unicode61 remove_diacritics 2'
        );

        CREATE TRIGGER IF NOT EXISTS trg_messages_ai
        AFTER INSERT ON messages
        BEGIN
            INSERT INTO messages_fts(message_id, conversation_id, content)
            VALUES (new.id, new.conversation_id, new.content);
        END;

        CREATE TRIGGER IF NOT EXISTS trg_messages_ad
        AFTER DELETE ON messages
        BEGIN
            DELETE FROM messages_fts WHERE message_id = old.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_messages_au
        AFTER UPDATE OF content ON messages
        BEGIN
            DELETE FROM messages_fts WHERE message_id = old.id;
            INSERT INTO messages_fts(message_id, conversation_id, content)
            VALUES (new.id, new.conversation_id, new.content);
        END;
        """
    )
