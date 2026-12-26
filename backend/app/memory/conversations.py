"""Archivio SQLite separato per la cronologia conversazionale persistente (V4).

Conservato in ``%LOCALAPPDATA%\\JARVIS\\database\\jarvis_conversations.db`` per
mantenere ben distinte la cronologia chat grezza e la memoria personale curata.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.memory.embeddings import tokenize_for_semantics
from app.memory.schema import apply_conversation_migrations, configure_sqlite_connection, utc_now_iso


@dataclass(frozen=True, slots=True)
class StoredConversation:
    id: str
    title: str
    project_id: str | None
    summary: str | None
    topics: tuple[str, ...]
    created_at: str
    updated_at: str
    message_count: int = 0


@dataclass(frozen=True, slots=True)
class StoredMessage:
    id: str
    conversation_id: str
    role: str
    content: str
    provider: str | None
    model: str | None
    created_at: str
    input_mode: str = "text"
    seq: int = 0
    metadata: dict[str, object] | None = None
    extraction_status: str = "pending"
    extraction_attempts: int = 0
    extraction_error: str | None = None
    extracted_count: int = 0
    extracted_at: str | None = None


def _row_to_message(row: sqlite3.Row) -> StoredMessage:
    keys = set(row.keys())
    raw_meta = row["metadata_json"] if "metadata_json" in keys else "{}"
    try:
        metadata = json.loads(raw_meta or "{}")
        if not isinstance(metadata, dict):
            metadata = {}
    except (json.JSONDecodeError, TypeError):
        metadata = {}
    return StoredMessage(
        id=str(row["id"]),
        conversation_id=str(row["conversation_id"]),
        role=str(row["role"]),
        content=str(row["content"]),
        provider=row["provider"],
        model=row["model"],
        created_at=str(row["created_at"]),
        input_mode=str(row["input_mode"]) if "input_mode" in keys and row["input_mode"] else "text",
        seq=int(row["seq"] or 0) if "seq" in keys else 0,
        metadata=metadata,
        extraction_status=(
            str(row["extraction_status"])
            if "extraction_status" in keys and row["extraction_status"]
            else "pending"
        ),
        extraction_attempts=int(row["extraction_attempts"] or 0) if "extraction_attempts" in keys else 0,
        extraction_error=row["extraction_error"] if "extraction_error" in keys else None,
        extracted_count=int(row["extracted_count"] or 0) if "extracted_count" in keys else 0,
        extracted_at=row["extracted_at"] if "extracted_at" in keys else None,
    )


def _derive_topics(text: str, limit: int = 8) -> list[str]:
    counts: dict[str, int] = {}
    for tok in tokenize_for_semantics(text):
        if tok.startswith("__") or len(tok) < 4:
            continue
        counts[tok] = counts.get(tok, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [word for word, _ in ranked[:limit]]


class ConversationStore:
    """Gestore thread-safe del DB conversazioni separato (archivio integrale)."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        configure_sqlite_connection(self._conn)
        self._has_fts5 = apply_conversation_migrations(self._conn, db_path=db_path)

    @property
    def db_path(self) -> Path:
        return self._db_path

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _upsert_conversation_locked(
        self,
        *,
        conversation_id: str,
        title_hint: str,
        topic_text: str,
        ts: str,
        project_id: str | None = None,
    ) -> None:
        row = self._conn.execute(
            "SELECT id, topics_json FROM conversations WHERE id = ?",
            (conversation_id,),
        ).fetchone()
        new_topics = _derive_topics(topic_text[:20_000])
        if row is None:
            first_line = (title_hint.strip().splitlines() or ["Nuova conversazione"])[0]
            title = first_line[:80] or "Nuova conversazione"
            self._conn.execute(
                """
                INSERT INTO conversations (id, title, project_id, summary, topics_json, created_at, updated_at)
                VALUES (?, ?, ?, NULL, ?, ?, ?)
                """,
                (conversation_id, title, project_id, json.dumps(new_topics), ts, ts),
            )
        else:
            try:
                existing = list(json.loads(row["topics_json"] or "[]"))
            except json.JSONDecodeError:
                existing = []
            merged = list(dict.fromkeys([*existing, *new_topics]))[:16]
            self._conn.execute(
                "UPDATE conversations SET updated_at = ?, topics_json = ?, project_id = COALESCE(?, project_id) WHERE id = ?",
                (ts, json.dumps(merged), project_id, conversation_id),
            )

    def _next_seq_locked(self, conversation_id: str) -> int:
        row = self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM messages WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        return int(row["max_seq"] or 0) + 1

    def record_user_message(
        self,
        *,
        conversation_id: str,
        message_id: str,
        content: str,
        occurred_at: datetime | None = None,
        project_id: str | None = None,
        input_mode: str = "text",
        metadata: dict[str, object] | None = None,
    ) -> None:
        """Persiste integralmente il messaggio utente subito, prima di qualsiasi chiamata AI."""
        ts = (occurred_at or datetime.now(timezone.utc)).isoformat()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        safe_mode = "voice" if input_mode == "voice" else "text"
        with self._lock:
            self._upsert_conversation_locked(
                conversation_id=conversation_id,
                title_hint=content,
                topic_text=content,
                ts=ts,
                project_id=project_id,
            )
            seq = self._next_seq_locked(conversation_id)
            self._conn.execute(
                """
                INSERT OR IGNORE INTO messages (
                    id, conversation_id, role, content, provider, model, created_at,
                    input_mode, seq, metadata_json, extraction_status, extraction_attempts
                ) VALUES (?, ?, 'user', ?, NULL, NULL, ?, ?, ?, ?, 'pending', 0)
                """,
                (message_id, conversation_id, content, ts, safe_mode, seq, meta_json),
            )
            self._conn.commit()

    def record_assistant_message(
        self,
        *,
        conversation_id: str,
        message_id: str,
        content: str,
        occurred_at: datetime | None = None,
        project_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> None:
        """Persiste integralmente la risposta di JARVIS (anche parziale in caso di abort)."""
        ts = (occurred_at or datetime.now(timezone.utc)).isoformat()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        with self._lock:
            self._upsert_conversation_locked(
                conversation_id=conversation_id,
                title_hint="Conversazione",
                topic_text=content,
                ts=ts,
                project_id=project_id,
            )
            existing = self._conn.execute(
                "SELECT id FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()
            if existing is None:
                seq = self._next_seq_locked(conversation_id)
                self._conn.execute(
                    """
                    INSERT INTO messages (
                        id, conversation_id, role, content, provider, model, created_at,
                        input_mode, seq, metadata_json, extraction_status, extraction_attempts
                    ) VALUES (?, ?, 'assistant', ?, ?, ?, ?, 'text', ?, ?, 'skipped', 0)
                    """,
                    (message_id, conversation_id, content, provider, model, ts, seq, meta_json),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE messages
                    SET content = ?, provider = COALESCE(?, provider), model = COALESCE(?, model), metadata_json = ?
                    WHERE id = ?
                    """,
                    (content, provider, model, meta_json, message_id),
                )
            self._conn.commit()

    def record_turn(
        self,
        *,
        conversation_id: str,
        user_message_id: str,
        user_content: str,
        assistant_message_id: str,
        assistant_content: str,
        occurred_at: datetime | None = None,
        project_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        input_mode: str = "text",
        user_metadata: dict[str, object] | None = None,
        assistant_metadata: dict[str, object] | None = None,
    ) -> None:
        self.record_user_message(
            conversation_id=conversation_id,
            message_id=user_message_id,
            content=user_content,
            occurred_at=occurred_at,
            project_id=project_id,
            input_mode=input_mode,
            metadata=user_metadata,
        )
        self.record_assistant_message(
            conversation_id=conversation_id,
            message_id=assistant_message_id,
            content=assistant_content,
            occurred_at=occurred_at,
            project_id=project_id,
            provider=provider,
            model=model,
            metadata=assistant_metadata,
        )

    def get_message(self, message_id: str) -> StoredMessage | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        return _row_to_message(row) if row is not None else None

    def update_message_extraction(
        self,
        message_id: str,
        *,
        status: str,
        attempts_inc: int = 1,
        error: str | None = None,
        extracted_count: int = 0,
    ) -> None:
        now = utc_now_iso()
        extracted_at = now if status in ("completed", "skipped") else None
        with self._lock:
            self._conn.execute(
                """
                UPDATE messages
                SET extraction_status = ?,
                    extraction_attempts = extraction_attempts + ?,
                    extraction_error = ?,
                    extracted_count = ?,
                    extracted_at = COALESCE(?, extracted_at)
                WHERE id = ?
                """,
                (status, max(0, attempts_inc), error, max(0, extracted_count), extracted_at, message_id),
            )
            self._conn.commit()

    def list_pending_extractions(
        self,
        *,
        limit: int = 50,
        max_attempts: int = 5,
        include_failed: bool = True,
    ) -> list[StoredMessage]:
        statuses = "('pending', 'failed')" if include_failed else "('pending')"
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM messages
                WHERE role = 'user'
                  AND extraction_status IN {statuses}
                  AND extraction_attempts < ?
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (max(1, max_attempts), max(1, min(limit, 500))),
            ).fetchall()
        return [_row_to_message(r) for r in rows]

    def get_extraction_stats(self) -> dict[str, int]:
        stats = {"pending": 0, "completed": 0, "failed": 0, "skipped": 0, "total_user_messages": 0}
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT extraction_status, COUNT(*) AS cnt
                FROM messages
                WHERE role = 'user'
                GROUP BY extraction_status
                """
            ).fetchall()
        for row in rows:
            st = str(row["extraction_status"] or "pending")
            cnt = int(row["cnt"] or 0)
            if st in stats:
                stats[st] = cnt
            stats["total_user_messages"] += cnt
        return stats

    def list_conversations(self, limit: int = 200) -> list[StoredConversation]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT c.*, COUNT(m.id) AS message_count
                FROM conversations c
                LEFT JOIN messages m ON m.conversation_id = c.id
                GROUP BY c.id
                ORDER BY c.updated_at DESC
                LIMIT ?
                """,
                (max(1, min(limit, 2000)),),
            ).fetchall()
        result: list[StoredConversation] = []
        for row in rows:
            try:
                topics = tuple(str(t) for t in json.loads(row["topics_json"] or "[]"))
            except json.JSONDecodeError:
                topics = ()
            result.append(
                StoredConversation(
                    id=str(row["id"]),
                    title=str(row["title"]),
                    project_id=row["project_id"],
                    summary=row["summary"],
                    topics=topics,
                    created_at=str(row["created_at"]),
                    updated_at=str(row["updated_at"]),
                    message_count=int(row["message_count"] or 0),
                )
            )
        return result

    def get_messages(
        self,
        conversation_id: str,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[StoredMessage]:
        with self._lock:
            if limit is None:
                rows = self._conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE conversation_id = ?
                    ORDER BY seq ASC, created_at ASC
                    """,
                    (conversation_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE conversation_id = ?
                    ORDER BY seq ASC, created_at ASC
                    LIMIT ? OFFSET ?
                    """,
                    (conversation_id, max(1, min(limit, 10_000)), max(0, offset)),
                ).fetchall()
        return [_row_to_message(row) for row in rows]

    def search_messages(
        self,
        query: str,
        limit: int = 16,
        *,
        exclude_conversation_id: str | None = None,
    ) -> list[StoredMessage]:
        cleaned = query.strip()
        if not cleaned:
            return []
        capped_limit = max(1, min(limit, 100))
        with self._lock:
            if self._has_fts5:
                tokens = [t for t in tokenize_for_semantics(cleaned) if not t.startswith("__")][:12]
                if tokens:
                    fts_query = " OR ".join(f'"{t}"' for t in tokens)
                    try:
                        if exclude_conversation_id:
                            rows = self._conn.execute(
                                """
                                SELECT m.* FROM messages_fts f
                                JOIN messages m ON m.id = f.message_id
                                WHERE messages_fts MATCH ? AND m.conversation_id != ?
                                ORDER BY bm25(messages_fts)
                                LIMIT ?
                                """,
                                (fts_query, exclude_conversation_id, capped_limit),
                            ).fetchall()
                        else:
                            rows = self._conn.execute(
                                """
                                SELECT m.* FROM messages_fts f
                                JOIN messages m ON m.id = f.message_id
                                WHERE messages_fts MATCH ?
                                ORDER BY bm25(messages_fts)
                                LIMIT ?
                                """,
                                (fts_query, capped_limit),
                            ).fetchall()
                        if rows:
                            return [_row_to_message(r) for r in rows]
                    except sqlite3.OperationalError:
                        pass

            like = f"%{cleaned}%"
            if exclude_conversation_id:
                rows = self._conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE content LIKE ? AND conversation_id != ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (like, exclude_conversation_id, capped_limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE content LIKE ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (like, capped_limit),
                ).fetchall()
        return [_row_to_message(r) for r in rows]

    def get_recent_other_messages(
        self,
        *,
        exclude_conversation_id: str,
        limit: int = 8,
    ) -> list[StoredMessage]:
        capped_limit = max(1, min(limit, 50))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM messages
                WHERE conversation_id != ? AND role IN ('user', 'assistant')
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (exclude_conversation_id, capped_limit),
            ).fetchall()
        rows.reverse()
        return [_row_to_message(r) for r in rows]

    def delete_conversation(self, conversation_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def wipe_all(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM messages")
            self._conn.execute("DELETE FROM conversations")
            self._conn.commit()

    def integrity_check(self) -> str:
        with self._lock:
            row = self._conn.execute("PRAGMA integrity_check").fetchone()
            return str(row[0]) if row else "unknown"

    def backup_to(self, target_path: Path) -> Path:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            dest = sqlite3.connect(str(target_path))
            try:
                self._conn.backup(dest)
            finally:
                dest.close()
        return target_path

    def export_all(self) -> dict[str, object]:
        with self._lock:
            convs = [dict(r) for r in self._conn.execute("SELECT * FROM conversations ORDER BY updated_at DESC").fetchall()]
            msgs = [dict(r) for r in self._conn.execute("SELECT * FROM messages ORDER BY created_at ASC, seq ASC").fetchall()]
        return {"exported_at": utc_now_iso(), "schema_version": 2, "conversations": convs, "messages": msgs}

    def import_all(self, data: dict[str, object], *, replace: bool = False) -> int:
        convs = data.get("conversations")
        msgs = data.get("messages")
        if not isinstance(convs, list) or not isinstance(msgs, list):
            return 0
        count = 0
        with self._lock:
            if replace:
                self._conn.execute("DELETE FROM messages")
                self._conn.execute("DELETE FROM conversations")
            for c in convs:
                if not isinstance(c, dict) or not c.get("id"):
                    continue
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO conversations (id, title, project_id, summary, topics_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(c["id"]),
                        str(c.get("title") or "Conversazione"),
                        c.get("project_id"),
                        c.get("summary"),
                        str(c.get("topics_json") or "[]"),
                        str(c.get("created_at") or utc_now_iso()),
                        str(c.get("updated_at") or utc_now_iso()),
                    ),
                )
            for idx, m in enumerate(msgs):
                if not isinstance(m, dict) or not m.get("conversation_id"):
                    continue
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO messages (
                        id, conversation_id, role, content, provider, model, created_at,
                        input_mode, seq, metadata_json, extraction_status, extraction_attempts,
                        extraction_error, extracted_count, extracted_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(m.get("id") or uuid.uuid4()),
                        str(m["conversation_id"]),
                        str(m.get("role") or "user"),
                        str(m.get("content") or ""),
                        m.get("provider"),
                        m.get("model"),
                        str(m.get("created_at") or utc_now_iso()),
                        str(m.get("input_mode") or "text"),
                        int(m.get("seq") if m.get("seq") is not None else idx + 1),
                        str(m.get("metadata_json") or "{}"),
                        str(m.get("extraction_status") or ("pending" if m.get("role") == "user" else "skipped")),
                        int(m.get("extraction_attempts") or 0),
                        m.get("extraction_error"),
                        int(m.get("extracted_count") or 0),
                        m.get("extracted_at"),
                    ),
                )
                count += 1
            self._conn.commit()
        return count
