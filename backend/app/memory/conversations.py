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


def _derive_topics(text: str, limit: int = 5) -> list[str]:
    counts: dict[str, int] = {}
    for tok in tokenize_for_semantics(text):
        if tok.startswith("__") or len(tok) < 4:
            continue
        counts[tok] = counts.get(tok, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [word for word, _ in ranked[:limit]]


class ConversationStore:
    """Gestore thread-safe del DB conversazioni separato."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        configure_sqlite_connection(self._conn)
        self._has_fts5 = apply_conversation_migrations(self._conn)

    @property
    def db_path(self) -> Path:
        return self._db_path

    def close(self) -> None:
        with self._lock:
            self._conn.close()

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
    ) -> None:
        ts = (occurred_at or datetime.now(timezone.utc)).isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT id, topics_json FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
            new_topics = _derive_topics(f"{user_content} {assistant_content}")
            if row is None:
                title = user_content.strip().splitlines()[0][:64] or "Nuova conversazione"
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
                merged = list(dict.fromkeys([*existing, *new_topics]))[:10]
                self._conn.execute(
                    "UPDATE conversations SET updated_at = ?, topics_json = ?, project_id = COALESCE(?, project_id) WHERE id = ?",
                    (ts, json.dumps(merged), project_id, conversation_id),
                )

            self._conn.execute(
                """
                INSERT OR IGNORE INTO messages (id, conversation_id, role, content, provider, model, created_at)
                VALUES (?, ?, 'user', ?, NULL, NULL, ?)
                """,
                (user_message_id, conversation_id, user_content, ts),
            )
            self._conn.execute(
                """
                INSERT OR IGNORE INTO messages (id, conversation_id, role, content, provider, model, created_at)
                VALUES (?, ?, 'assistant', ?, ?, ?, ?)
                """,
                (assistant_message_id, conversation_id, assistant_content, provider, model, ts),
            )
            self._conn.commit()

    def list_conversations(self, limit: int = 50) -> list[StoredConversation]:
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
                (max(1, min(limit, 200)),),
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

    def get_messages(self, conversation_id: str, limit: int = 200) -> list[StoredMessage]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM messages
                WHERE conversation_id = ?
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (conversation_id, max(1, min(limit, 500))),
            ).fetchall()
        return [
            StoredMessage(
                id=str(row["id"]),
                conversation_id=str(row["conversation_id"]),
                role=str(row["role"]),
                content=str(row["content"]),
                provider=row["provider"],
                model=row["model"],
                created_at=str(row["created_at"]),
            )
            for row in rows
        ]

    def search_messages(
        self,
        query: str,
        limit: int = 12,
        *,
        exclude_conversation_id: str | None = None,
    ) -> list[StoredMessage]:
        cleaned = query.strip()
        if not cleaned:
            return []
        capped_limit = max(1, min(limit, 50))
        with self._lock:
            if self._has_fts5:
                tokens = [t for t in tokenize_for_semantics(cleaned) if not t.startswith("__")][:8]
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
                            return [
                                StoredMessage(
                                    id=str(r["id"]),
                                    conversation_id=str(r["conversation_id"]),
                                    role=str(r["role"]),
                                    content=str(r["content"]),
                                    provider=r["provider"],
                                    model=r["model"],
                                    created_at=str(r["created_at"]),
                                )
                                for r in rows
                            ]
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
        return [
            StoredMessage(
                id=str(r["id"]),
                conversation_id=str(r["conversation_id"]),
                role=str(r["role"]),
                content=str(r["content"]),
                provider=r["provider"],
                model=r["model"],
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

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
        # Ordine cronologico crescente per lettura più naturale nel prompt.
        rows.reverse()
        return [
            StoredMessage(
                id=str(r["id"]),
                conversation_id=str(r["conversation_id"]),
                role=str(r["role"]),
                content=str(r["content"]),
                provider=r["provider"],
                model=r["model"],
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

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
            msgs = [dict(r) for r in self._conn.execute("SELECT * FROM messages ORDER BY created_at ASC").fetchall()]
        return {"exported_at": utc_now_iso(), "conversations": convs, "messages": msgs}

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
            for m in msgs:
                if not isinstance(m, dict) or not m.get("conversation_id"):
                    continue
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO messages (id, conversation_id, role, content, provider, model, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(m.get("id") or uuid.uuid4()),
                        str(m["conversation_id"]),
                        str(m.get("role") or "user"),
                        str(m.get("content") or ""),
                        m.get("provider"),
                        m.get("model"),
                        str(m.get("created_at") or utc_now_iso()),
                    ),
                )
                count += 1
            self._conn.commit()
        return count
