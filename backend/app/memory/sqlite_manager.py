"""Implementazione reale ``SQLiteMemoryManager`` per JARVIS Personal Memory (V4).

Caratteristiche principali:
- Persistenza SQLite locale in ``%LOCALAPPDATA%\\JARVIS\\database\\jarvis_memory.db``.
- Cronologia conversazioni separata in ``database/jarvis_conversations.db``.
- Ricerca ibrida FTS5 (BM25) + embeddings locali (Ollama neurale o fallback hash italiano)
  + importanza + recenza + contesto progetto + espansione dei collegamenti nel grafo.
- Apprendimento automatico conservativo, deduplicazione, aggiornamento di ricordi
  esistenti, rilevamento contraddizioni (``supersedes_id`` / ``superseded_by_id`` /
  link ``contradicts``) e filtri espliciti per dati sensibili/ristretti.
- Backup online automatici a rotazione, ripristino, verifica integrità ed export/import JSON.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.memory.base import (
    ALL_MEMORY_KINDS,
    EpistemicStatus,
    MemoryContext,
    MemoryKind,
    MemoryLink,
    MemoryLinkRelation,
    MemoryManager,
    MemoryRecord,
    MemoryRetrievalRequest,
    MemoryStatus,
    MemoryTurnEvent,
    SensitivityLevel,
)
from app.memory.conversations import ConversationStore
from app.memory.experience_store import ExperienceStore
from app.memory.embeddings import (
    CompositeEmbeddingProvider,
    cosine_similarity,
    pack_vector,
    tokenize_for_semantics,
    unpack_vector,
)
from app.memory.extractor import (
    detect_conversation_recall_query,
    detect_polarity,
    detect_recall_query,
    detect_sensitivity,
    extract_memory_candidates,
    is_broad_profile_recall,
    normalize_key,
    segment_text_for_extraction,
)
from app.memory.schema import (
    MEMORY_SCHEMA_VERSION,
    apply_memory_migrations,
    configure_sqlite_connection,
    utc_now_iso,
)

logger = logging.getLogger("jarvis.memory")

DEFAULT_AUTO_LEARN_CATEGORIES: dict[str, bool] = {
    "personal": True,
    "preference": True,
    "project": True,
    "conversational": True,
    "semantic": True,
    "temporal": True,
    "procedural": True,
    "episodic": True,
    "working": True,
}

DEFAULT_MEMORY_POLICY: dict[str, object] = {
    "auto_learn_enabled": True,
    "auto_learn_categories": DEFAULT_AUTO_LEARN_CATEGORIES,
    "auto_extract_episodic": True,
    "extraction_segment_chars": 1200,
    "allow_sensitive_auto_save": False,
    "allow_sensitive_in_prompt": False,
    "save_conversations": True,
    "max_context_chars": 3200,
    "embedding_model": "",
    "backup_retention": 10,
}

_BACKUP_FILENAME_PREFIX = "jarvis_memory_"


def _parse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _row_to_record(
    row: sqlite3.Row,
    *,
    score: float | None = None,
    match_reason: str | None = None,
) -> MemoryRecord:
    try:
        tags = tuple(str(t) for t in json.loads(row["tags_json"] or "[]"))
    except json.JSONDecodeError:
        tags = ()
    return MemoryRecord(
        id=str(row["id"]),
        kind=row["kind"],  # type: ignore[arg-type]
        title=str(row["title"]),
        content=str(row["content"]),
        source=str(row["source"]),
        epistemic_status=row["epistemic_status"],  # type: ignore[arg-type]
        confidence=float(row["confidence"]),
        importance=float(row["importance"]),
        sensitivity=row["sensitivity"],  # type: ignore[arg-type]
        status=row["status"],  # type: ignore[arg-type]
        project_id=row["project_id"],
        conversation_id=row["conversation_id"],
        source_message_id=row["source_message_id"],
        supersedes_id=row["supersedes_id"],
        superseded_by_id=row["superseded_by_id"],
        valid_from=row["valid_from"],
        valid_until=row["valid_until"],
        event_date=row["event_date"],
        tags=tags,
        access_count=int(row["access_count"] or 0),
        last_accessed_at=_parse_dt(row["last_accessed_at"]),
        created_at=_parse_dt(row["created_at"]),
        updated_at=_parse_dt(row["updated_at"]),
        score=score,
        match_reason=match_reason,
    )


def _row_to_link(row: sqlite3.Row) -> MemoryLink:
    return MemoryLink(
        id=str(row["id"]),
        source_id=str(row["source_id"]),
        target_id=str(row["target_id"]),
        relation=row["relation"],  # type: ignore[arg-type]
        weight=float(row["weight"]),
        reason=row["reason"],
        created_at=_parse_dt(row["created_at"]),
    )


def _jaccard_tokens(a: str, b: str) -> float:
    ta = set(tokenize_for_semantics(a))
    tb = set(tokenize_for_semantics(b))
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    return inter / union if union else 0.0


def _recency_score(updated_at: datetime | None, event_date: str | None, valid_until: str | None) -> float:
    now = datetime.now(timezone.utc)
    if valid_until:
        due = _parse_dt(valid_until)
        if due is not None:
            days_until = (due - now).total_seconds() / 86400.0
            if -1 <= days_until <= 14:
                return 1.0
    if event_date:
        ev = _parse_dt(event_date)
        if ev is not None:
            days_away = abs((ev - now).total_seconds()) / 86400.0
            if days_away <= 7:
                return 0.95
    if updated_at is None:
        return 0.5
    age_days = max(0.0, (now - updated_at).total_seconds() / 86400.0)
    # Emivita ~45 giorni: ricorda bene le ultime settimane senza dimenticare il passato.
    return math.exp(-age_days / 65.0)


class SQLiteMemoryManager(MemoryManager):
    """Gestore completo di memoria personale locale con SQLite, FTS5 e ricerca ibrida."""

    def __init__(
        self,
        *,
        data_dir: Path,
        ollama_url: str = "http://127.0.0.1:11434",
        embedding_model: str | None = None,
    ) -> None:
        self._data_dir = data_dir.expanduser().resolve()
        self._db_dir = self._data_dir / "database"
        self._memory_dir = self._data_dir / "memory"
        self._backups_dir = self._memory_dir / "backups"
        self._embeddings_dir = self._memory_dir / "embeddings"
        for d in (self._db_dir, self._memory_dir, self._backups_dir, self._embeddings_dir):
            d.mkdir(parents=True, exist_ok=True)

        self._db_path = self._db_dir / "jarvis_memory.db"
        self._conversations = ConversationStore(self._db_dir / "jarvis_conversations.db")
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        configure_sqlite_connection(self._conn)
        self._has_fts5 = apply_memory_migrations(self._conn, db_path=self._db_path)
        self._experiences = ExperienceStore(
            conn=self._conn,
            lock=self._lock,
            has_fts5=self._has_fts5,
        )

        self._embedder = CompositeEmbeddingProvider(
            ollama_url=ollama_url,
            preferred_model=embedding_model or None,
        )
        self._ensure_default_policy()
        self._maybe_startup_backup()

    @property
    def persistent(self) -> bool:
        return True

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def backups_dir(self) -> Path:
        return self._backups_dir

    @property
    def conversations(self) -> ConversationStore:
        return self._conversations

    @property
    def experiences(self) -> ExperienceStore:
        return self._experiences

    @property
    def has_fts5(self) -> bool:
        return self._has_fts5

    def close(self) -> None:
        with self._lock:
            self._conn.close()
        self._conversations.close()

    # --- Impostazioni e policy di apprendimento ---

    def _ensure_default_policy(self) -> None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM memory_settings WHERE key = 'policy'"
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO memory_settings (key, value_json, updated_at) VALUES ('policy', ?, ?)",
                    (json.dumps(DEFAULT_MEMORY_POLICY), utc_now_iso()),
                )
                self._conn.commit()

    def get_policy(self) -> dict[str, object]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM memory_settings WHERE key = 'policy'"
            ).fetchone()
        policy: dict[str, object] = {
            **DEFAULT_MEMORY_POLICY,
            "auto_learn_categories": dict(DEFAULT_AUTO_LEARN_CATEGORIES),
        }
        if row is not None:
            try:
                stored = json.loads(row["value_json"])
                if isinstance(stored, dict):
                    cats = stored.get("auto_learn_categories")
                    policy.update(stored)
                    if isinstance(cats, dict):
                        merged_cats = dict(DEFAULT_AUTO_LEARN_CATEGORIES)
                        for k, v in cats.items():
                            if k in merged_cats:
                                merged_cats[k] = bool(v)
                        policy["auto_learn_categories"] = merged_cats
            except json.JSONDecodeError:
                pass
        return policy

    def update_policy(self, patch: dict[str, object]) -> dict[str, object]:
        current = self.get_policy()
        allowed_bool = (
            "auto_learn_enabled",
            "auto_extract_episodic",
            "allow_sensitive_auto_save",
            "allow_sensitive_in_prompt",
            "save_conversations",
        )
        for key in allowed_bool:
            if key in patch and isinstance(patch[key], bool):
                current[key] = patch[key]

        if "max_context_chars" in patch:
            try:
                val = int(patch["max_context_chars"])  # type: ignore[arg-type]
                current["max_context_chars"] = max(400, min(val, 24_000))
            except (TypeError, ValueError):
                pass

        if "extraction_segment_chars" in patch:
            try:
                val = int(patch["extraction_segment_chars"])  # type: ignore[arg-type]
                current["extraction_segment_chars"] = max(400, min(val, 6000))
            except (TypeError, ValueError):
                pass

        if "backup_retention" in patch:
            try:
                val = int(patch["backup_retention"])  # type: ignore[arg-type]
                current["backup_retention"] = max(1, min(val, 50))
            except (TypeError, ValueError):
                pass

        if "embedding_model" in patch and isinstance(patch["embedding_model"], str):
            model = patch["embedding_model"].strip()[:120]
            current["embedding_model"] = model
            self._embedder = CompositeEmbeddingProvider(
                ollama_url=self._embedder._ollama_url,
                preferred_model=model or None,
            )

        if "auto_learn_categories" in patch and isinstance(patch["auto_learn_categories"], dict):
            cats = dict(current["auto_learn_categories"])  # type: ignore[arg-type]
            for k, v in patch["auto_learn_categories"].items():
                if k in DEFAULT_AUTO_LEARN_CATEGORIES:
                    cats[k] = bool(v)
            current["auto_learn_categories"] = cats

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO memory_settings (key, value_json, updated_at)
                VALUES ('policy', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (json.dumps(current), utc_now_iso()),
            )
            self._conn.commit()
        return current

    # --- Embedding helpers ---

    def _upsert_embedding_sync(self, memory_id: str, model_name: str, vector: list[float]) -> None:
        if not vector:
            return
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO memory_embeddings (memory_id, model, dimensions, vector, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(memory_id) DO UPDATE SET
                    model = excluded.model,
                    dimensions = excluded.dimensions,
                    vector = excluded.vector,
                    updated_at = excluded.updated_at
                """,
                (memory_id, model_name, len(vector), pack_vector(vector), utc_now_iso()),
            )
            self._conn.commit()

    def _store_embedding_fallback(self, memory_id: str, text: str) -> None:
        model_name, vec = self._embedder.embed_fallback_sync(text)
        self._upsert_embedding_sync(memory_id, model_name, vec)

    async def _store_embedding_async(self, memory_id: str, text: str) -> None:
        vec = await self._embedder.embed(text)
        self._upsert_embedding_sync(memory_id, self._embedder.model_name, vec)

    # --- CRUD ricordi ---

    def create_memory_sync(
        self,
        *,
        kind: MemoryKind,
        title: str,
        content: str,
        source: str = "Inserimento manuale",
        epistemic_status: EpistemicStatus = "stated_fact",
        confidence: float = 0.9,
        importance: float = 0.7,
        sensitivity: SensitivityLevel | None = None,
        project_id: str | None = None,
        conversation_id: str | None = None,
        source_message_id: str | None = None,
        valid_from: str | None = None,
        valid_until: str | None = None,
        event_date: str | None = None,
        tags: list[str] | tuple[str, ...] = (),
        normalized_key: str | None = None,
        supersedes_id: str | None = None,
        auto_link: bool = True,
    ) -> MemoryRecord:
        mem_id = str(uuid.uuid4())
        now = utc_now_iso()
        clean_title = title.strip()[:200]
        clean_content = content.strip()
        if not clean_title or not clean_content:
            raise ValueError("Titolo e contenuto del ricordo non possono essere vuoti.")

        effective_sensitivity = sensitivity or detect_sensitivity(f"{clean_title} {clean_content}")
        effective_key = normalized_key or normalize_key(kind, f"{clean_title} {clean_content[:80]}")
        clean_tags = list(dict.fromkeys(str(t).strip()[:40] for t in tags if str(t).strip()))

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO memories (
                    id, kind, title, content, normalized_key, source,
                    epistemic_status, confidence, importance, sensitivity, status,
                    project_id, conversation_id, source_message_id,
                    supersedes_id, superseded_by_id,
                    valid_from, valid_until, event_date,
                    tags_json, access_count, last_accessed_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, NULL, ?, ?, ?, ?, 0, NULL, ?, ?)
                """,
                (
                    mem_id,
                    kind,
                    clean_title,
                    clean_content,
                    effective_key,
                    source.strip()[:200] or "Inserimento manuale",
                    epistemic_status,
                    max(0.0, min(1.0, float(confidence))),
                    max(0.0, min(1.0, float(importance))),
                    effective_sensitivity,
                    project_id,
                    conversation_id,
                    source_message_id,
                    supersedes_id,
                    valid_from,
                    valid_until,
                    event_date,
                    json.dumps(clean_tags),
                    now,
                    now,
                ),
            )
            if supersedes_id:
                self._conn.execute(
                    """
                    UPDATE memories
                    SET status = 'superseded', superseded_by_id = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (mem_id, now, supersedes_id),
                )
                self._create_link_locked(
                    source_id=mem_id,
                    target_id=supersedes_id,
                    relation="supersedes",
                    weight=1.0,
                    reason="Aggiornamento di un ricordo precedente",
                )
            self._conn.commit()

        self._store_embedding_fallback(mem_id, f"{clean_title}\n{clean_content}\n{' '.join(clean_tags)}")
        if auto_link:
            self._auto_link_neighbors(mem_id, f"{clean_title} {clean_content}", project_id=project_id)

        record = self.get_memory(mem_id)
        if record is None:
            raise RuntimeError("Errore interno durante il salvataggio del ricordo.")
        return record

    async def create_memory(self, **kwargs: object) -> MemoryRecord:
        record = await asyncio.to_thread(self.create_memory_sync, **kwargs)  # type: ignore[arg-type]
        try:
            await self._store_embedding_async(
                record.id, f"{record.title}\n{record.content}\n{' '.join(record.tags)}"
            )
        except Exception:
            pass
        return record

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return _row_to_record(row) if row is not None else None

    def update_memory(
        self,
        memory_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        kind: MemoryKind | None = None,
        source: str | None = None,
        epistemic_status: EpistemicStatus | None = None,
        confidence: float | None = None,
        importance: float | None = None,
        sensitivity: SensitivityLevel | None = None,
        status: MemoryStatus | None = None,
        project_id: str | None = ...,  # type: ignore[assignment]
        valid_from: str | None = ...,  # type: ignore[assignment]
        valid_until: str | None = ...,  # type: ignore[assignment]
        event_date: str | None = ...,  # type: ignore[assignment]
        tags: list[str] | None = None,
    ) -> MemoryRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
            if row is None:
                return None

            new_title = title.strip()[:200] if title is not None else str(row["title"])
            new_content = content.strip() if content is not None else str(row["content"])
            new_kind = kind if kind is not None else str(row["kind"])
            new_source = source.strip()[:200] if source is not None else str(row["source"])
            new_epistemic = epistemic_status if epistemic_status is not None else str(row["epistemic_status"])
            new_conf = max(0.0, min(1.0, float(confidence))) if confidence is not None else float(row["confidence"])
            new_imp = max(0.0, min(1.0, float(importance))) if importance is not None else float(row["importance"])
            new_sens = sensitivity if sensitivity is not None else str(row["sensitivity"])
            new_status = status if status is not None else str(row["status"])
            new_project = row["project_id"] if project_id is ... else project_id
            new_vf = row["valid_from"] if valid_from is ... else valid_from
            new_vu = row["valid_until"] if valid_until is ... else valid_until
            new_ed = row["event_date"] if event_date is ... else event_date
            new_tags = (
                json.dumps(list(dict.fromkeys(str(t).strip()[:40] for t in tags if str(t).strip())))
                if tags is not None
                else str(row["tags_json"])
            )
            now = utc_now_iso()

            self._conn.execute(
                """
                UPDATE memories
                SET kind = ?, title = ?, content = ?, source = ?,
                    epistemic_status = ?, confidence = ?, importance = ?,
                    sensitivity = ?, status = ?, project_id = ?,
                    valid_from = ?, valid_until = ?, event_date = ?,
                    tags_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_kind,
                    new_title,
                    new_content,
                    new_source,
                    new_epistemic,
                    new_conf,
                    new_imp,
                    new_sens,
                    new_status,
                    new_project,
                    new_vf,
                    new_vu,
                    new_ed,
                    new_tags,
                    now,
                    memory_id,
                ),
            )
            self._conn.commit()

        self._store_embedding_fallback(memory_id, f"{new_title}\n{new_content}")
        return self.get_memory(memory_id)

    def delete_memory(self, memory_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def delete_category(self, kind: MemoryKind) -> int:
        self.create_backup(reason=f"pre_delete_category_{kind}")
        with self._lock:
            cur = self._conn.execute("DELETE FROM memories WHERE kind = ?", (kind,))
            self._conn.commit()
            return cur.rowcount

    def wipe_all(self, *, include_conversations: bool = False) -> dict[str, int]:
        self.create_backup(reason="pre_wipe")
        with self._lock:
            cur = self._conn.execute("DELETE FROM memories")
            self._conn.execute("DELETE FROM memory_links")
            self._conn.execute("DELETE FROM memory_embeddings")
            self._conn.commit()
            deleted_memories = cur.rowcount
        if include_conversations:
            self._conversations.wipe_all()
        return {"deleted_memories": deleted_memories}

    def list_memories(
        self,
        *,
        kind: MemoryKind | None = None,
        status: MemoryStatus | None = None,
        project_id: str | None = None,
        include_superseded: bool = True,
        include_sensitive: bool = True,
        limit: int = 200,
    ) -> list[MemoryRecord]:
        clauses: list[str] = []
        params: list[object] = []
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        elif not include_superseded:
            clauses.append("status = 'active'")
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(project_id)
        if not include_sensitive:
            clauses.append("sensitivity = 'normal'")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM memories {where_sql} ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, min(limit, 1000)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_record(r) for r in rows]

    # --- Collegamenti nel grafo semantico ---

    def _create_link_locked(
        self,
        *,
        source_id: str,
        target_id: str,
        relation: MemoryLinkRelation,
        weight: float = 0.7,
        reason: str | None = None,
    ) -> MemoryLink | None:
        if source_id == target_id:
            return None
        link_id = str(uuid.uuid4())
        now = utc_now_iso()
        try:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO memory_links (id, source_id, target_id, relation, weight, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (link_id, source_id, target_id, relation, max(0.0, min(1.0, weight)), reason, now),
            )
            row = self._conn.execute(
                """
                SELECT * FROM memory_links
                WHERE source_id = ? AND target_id = ? AND relation = ?
                """,
                (source_id, target_id, relation),
            ).fetchone()
            return _row_to_link(row) if row is not None else None
        except sqlite3.IntegrityError:
            return None

    def create_link(
        self,
        *,
        source_id: str,
        target_id: str,
        relation: MemoryLinkRelation = "related_to",
        weight: float = 0.7,
        reason: str | None = None,
    ) -> MemoryLink | None:
        with self._lock:
            link = self._create_link_locked(
                source_id=source_id,
                target_id=target_id,
                relation=relation,
                weight=weight,
                reason=reason,
            )
            self._conn.commit()
            return link

    def get_links_for_memory(self, memory_id: str) -> list[MemoryLink]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM memory_links
                WHERE source_id = ? OR target_id = ?
                ORDER BY weight DESC, created_at DESC
                """,
                (memory_id, memory_id),
            ).fetchall()
        return [_row_to_link(r) for r in rows]

    def list_all_links(self, limit: int = 500) -> list[MemoryLink]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM memory_links ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 2000)),),
            ).fetchall()
        return [_row_to_link(r) for r in rows]

    def delete_link(self, link_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM memory_links WHERE id = ?", (link_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def _auto_link_neighbors(
        self,
        memory_id: str,
        text: str,
        *,
        project_id: str | None = None,
    ) -> None:
        _, query_vec = self._embedder.embed_fallback_sync(text)
        fallback_model = self._embedder._fallback.model_name
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT m.id, m.title, m.content, m.project_id, e.vector, e.model
                FROM memories m
                LEFT JOIN memory_embeddings e ON e.memory_id = m.id
                WHERE m.id != ? AND m.status = 'active'
                ORDER BY m.updated_at DESC
                LIMIT 200
                """,
                (memory_id,),
            ).fetchall()

            candidates: list[tuple[float, str, MemoryLinkRelation, str]] = []
            for row in rows:
                other_id = str(row["id"])
                same_proj = bool(project_id and row["project_id"] == project_id)
                sim = 0.0
                if row["vector"] and row["model"] == fallback_model:
                    sim = cosine_similarity(query_vec, unpack_vector(row["vector"]))
                else:
                    sim = _jaccard_tokens(text, f"{row['title']} {row['content']}")

                if same_proj and sim >= 0.2:
                    candidates.append(
                        (sim + 0.15, other_id, "part_of_project", f"Stesso progetto: {project_id}")
                    )
                elif sim >= 0.42:
                    candidates.append(
                        (sim, other_id, "related_to", "Collegamento semantico automatico")
                    )

            candidates.sort(key=lambda item: item[0], reverse=True)
            for weight, other_id, relation, reason in candidates[:3]:
                self._create_link_locked(
                    source_id=memory_id,
                    target_id=other_id,
                    relation=relation,
                    weight=min(1.0, weight),
                    reason=reason,
                )
            if candidates:
                self._conn.commit()

    # --- Ricerca ibrida (FTS5 BM25 + Semantica Vettoriale + Grafo + Recenza) ---

    def _fts_candidates(
        self,
        query: str,
        *,
        kinds: tuple[MemoryKind, ...],
        include_sensitive: bool,
        include_superseded: bool,
        limit: int = 40,
    ) -> dict[str, float]:
        tokens = [t for t in tokenize_for_semantics(query) if not t.startswith("__")][:10]
        if not tokens:
            return {}
        scores: dict[str, float] = {}
        with self._lock:
            if self._has_fts5:
                fts_query = " OR ".join(f'"{t}"' for t in tokens)
                try:
                    rows = self._conn.execute(
                        """
                        SELECT f.memory_id, bm25(memories_fts) AS rank
                        FROM memories_fts f
                        JOIN memories m ON m.id = f.memory_id
                        WHERE memories_fts MATCH ?
                        ORDER BY rank
                        LIMIT ?
                        """,
                        (fts_query, limit),
                    ).fetchall()
                    for row in rows:
                        # bm25 in SQLite FTS5 è negativo (più basso = migliore).
                        raw = float(row["rank"] or 0.0)
                        scores[str(row["memory_id"])] = 1.0 / (1.0 + math.exp(raw * 0.5))
                except sqlite3.OperationalError:
                    pass

            if not scores:
                like_clauses = " OR ".join("(title LIKE ? OR content LIKE ?)" for _ in tokens[:4])
                params: list[object] = []
                for t in tokens[:4]:
                    params.extend([f"%{t}%", f"%{t}%"])
                params.append(limit)
                rows = self._conn.execute(
                    f"SELECT id FROM memories WHERE ({like_clauses}) LIMIT ?",
                    params,
                ).fetchall()
                for row in rows:
                    scores[str(row["id"])] = 0.55
        return scores

    async def search_hybrid(
        self,
        query: str,
        *,
        project_id: str | None = None,
        kinds: tuple[MemoryKind, ...] = ALL_MEMORY_KINDS,
        limit: int = 12,
        include_sensitive: bool = False,
        include_superseded: bool = False,
    ) -> list[MemoryRecord]:
        cleaned = query.strip()
        if not cleaned:
            return self.list_memories(
                include_sensitive=include_sensitive,
                include_superseded=include_superseded,
                limit=limit,
            )

        fts_map = self._fts_candidates(
            cleaned,
            kinds=kinds,
            include_sensitive=include_sensitive,
            include_superseded=include_superseded,
            limit=60,
        )

        query_vec: list[float] = []
        active_model = self._embedder.model_name
        try:
            query_vec = await self._embedder.embed(cleaned)
            active_model = self._embedder.model_name
        except Exception:
            active_model, query_vec = self._embedder.embed_fallback_sync(cleaned)

        fallback_model, fallback_vec = self._embedder.embed_fallback_sync(cleaned)

        kind_set = set(kinds)
        fts_ids = list(fts_map.keys())
        with self._lock:
            recent_rows = self._conn.execute(
                """
                SELECT m.*, e.vector AS emb_vector, e.model AS emb_model
                FROM memories m
                LEFT JOIN memory_embeddings e ON e.memory_id = m.id
                WHERE m.status IN ('active', 'superseded')
                ORDER BY m.importance DESC, m.updated_at DESC
                LIMIT 2000
                """
            ).fetchall()
            row_by_id: dict[str, sqlite3.Row] = {str(r["id"]): r for r in recent_rows}
            missing_fts = [mid for mid in fts_ids if mid not in row_by_id]
            if missing_fts:
                placeholders = ",".join("?" for _ in missing_fts)
                extra_rows = self._conn.execute(
                    f"""
                    SELECT m.*, e.vector AS emb_vector, e.model AS emb_model
                    FROM memories m
                    LEFT JOIN memory_embeddings e ON e.memory_id = m.id
                    WHERE m.id IN ({placeholders})
                    """,
                    missing_fts,
                ).fetchall()
                for r in extra_rows:
                    row_by_id[str(r["id"])] = r
            rows = list(row_by_id.values())

        scored: list[tuple[float, str, sqlite3.Row]] = []
        for row in rows:
            mem_id = str(row["id"])
            row_by_id[mem_id] = row
            if row["kind"] not in kind_set:
                continue
            if not include_superseded and row["status"] != "active":
                continue
            if not include_sensitive and row["sensitivity"] != "normal":
                continue
            if row["sensitivity"] == "restricted" and not include_sensitive:
                continue

            fts_score = fts_map.get(mem_id, 0.0)
            emb_score = 0.0
            if row["emb_vector"] and row["emb_model"] == active_model and query_vec:
                emb_score = cosine_similarity(query_vec, unpack_vector(row["emb_vector"]))
            elif row["emb_vector"] and row["emb_model"] == fallback_model and fallback_vec:
                emb_score = cosine_similarity(fallback_vec, unpack_vector(row["emb_vector"]))
            else:
                _, doc_vec = self._embedder.embed_fallback_sync(
                    f"{row['title']} {row['content']} {row['tags_json']}"
                )
                emb_score = cosine_similarity(fallback_vec, doc_vec)

            relevance = max(fts_score * 0.52 + emb_score * 0.48, emb_score * 0.78)
            if relevance < 0.14 and fts_score == 0.0:
                continue

            importance = float(row["importance"] or 0.5)
            recency = _recency_score(
                _parse_dt(row["updated_at"]),
                row["event_date"],
                row["valid_until"],
            )
            proj_bonus = 0.22 if (project_id and row["project_id"] == project_id) else 0.0
            status_penalty = -0.18 if row["status"] == "superseded" else 0.0

            final_score = relevance * 0.62 + importance * 0.18 + recency * 0.14 + proj_bonus + status_penalty
            if final_score <= 0.15:
                continue

            reasons: list[str] = []
            if fts_score >= 0.35:
                reasons.append("testo")
            if emb_score >= 0.28:
                reasons.append("semantica")
            if proj_bonus > 0:
                reasons.append("progetto")
            scored.append((final_score, ", ".join(reasons) or "rilevanza", row))

        scored.sort(key=lambda item: item[0], reverse=True)
        results_map: dict[str, MemoryRecord] = {}
        seed_ids: list[str] = []
        for score, reason, row in scored[:limit]:
            mem_id = str(row["id"])
            seed_ids.append(mem_id)
            results_map[mem_id] = _row_to_record(row, score=round(score, 4), match_reason=reason)

        # Espansione 1-hop dei collegamenti nel grafo per ricostruire il contesto trasversale.
        if seed_ids and len(results_map) < limit:
            placeholders = ",".join("?" for _ in seed_ids[:4])
            with self._lock:
                link_rows = self._conn.execute(
                    f"""
                    SELECT source_id, target_id, relation, weight
                    FROM memory_links
                    WHERE source_id IN ({placeholders}) OR target_id IN ({placeholders})
                    ORDER BY weight DESC
                    LIMIT 20
                    """,
                    (*seed_ids[:4], *seed_ids[:4]),
                ).fetchall()
            for lr in link_rows:
                if len(results_map) >= limit:
                    break
                for cand_id in (str(lr["source_id"]), str(lr["target_id"])):
                    if cand_id in results_map or cand_id not in row_by_id:
                        continue
                    r = row_by_id[cand_id]
                    if r["kind"] not in kind_set:
                        continue
                    if not include_superseded and r["status"] != "active":
                        continue
                    if not include_sensitive and r["sensitivity"] != "normal":
                        continue
                    results_map[cand_id] = _row_to_record(
                        r,
                        score=round(float(lr["weight"]) * 0.45, 4),
                        match_reason=f"collegato ({lr['relation']})",
                    )
                    break

        ordered = sorted(results_map.values(), key=lambda m: (m.score or 0.0), reverse=True)[:limit]
        self._mark_accessed([m.id for m in ordered])
        return ordered

    def _mark_accessed(self, memory_ids: list[str]) -> None:
        if not memory_ids:
            return
        now = utc_now_iso()
        with self._lock:
            placeholders = ",".join("?" for _ in memory_ids)
            self._conn.execute(
                f"""
                UPDATE memories
                SET access_count = access_count + 1, last_accessed_at = ?
                WHERE id IN ({placeholders})
                """,
                (now, *memory_ids),
            )
            self._conn.commit()

    # --- Interfaccia MemoryManager usata da ChatService ---

    def _get_core_profile_memories(
        self,
        *,
        kinds: tuple[MemoryKind, ...],
        include_sensitive: bool,
        limit: int = 10,
    ) -> list[MemoryRecord]:
        """Recupera i fatti di profilo chiave attivi (nome, città, preferenze, progetti)."""
        kind_set = set(kinds)
        clauses = ["status = 'active'"]
        if not include_sensitive:
            clauses.append("sensitivity = 'normal'")
        else:
            clauses.append("sensitivity != 'restricted'")
        clauses.append(
            "(normalized_key LIKE 'slot:%' OR (kind IN ('personal', 'preference', 'project') AND importance >= 0.72))"
        )
        where_sql = " AND ".join(clauses)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM memories
                WHERE {where_sql}
                ORDER BY
                    CASE WHEN normalized_key LIKE 'slot:%' THEN 1 ELSE 0 END DESC,
                    importance DESC,
                    updated_at DESC
                LIMIT ?
                """,
                (max(1, min(limit, 40)),),
            ).fetchall()
        return [
            _row_to_record(r, match_reason="profilo")
            for r in rows
            if r["kind"] in kind_set
        ]

    def _get_broad_profile_memories(
        self,
        *,
        kinds: tuple[MemoryKind, ...],
        include_sensitive: bool,
        limit: int = 24,
    ) -> list[MemoryRecord]:
        """Recupera tutti i ricordi attivi rilevanti per domande tipo 'Cosa sai di me?'."""
        kind_set = set(kinds)
        clauses = ["status = 'active'"]
        if not include_sensitive:
            clauses.append("sensitivity = 'normal'")
        else:
            clauses.append("sensitivity != 'restricted'")
        where_sql = " AND ".join(clauses)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM memories
                WHERE {where_sql}
                ORDER BY
                    CASE WHEN normalized_key LIKE 'slot:%' THEN 1 ELSE 0 END DESC,
                    importance DESC,
                    updated_at DESC
                LIMIT ?
                """,
                (max(1, min(limit, 60)),),
            ).fetchall()
        return [
            _row_to_record(r, match_reason="profilo")
            for r in rows
            if r["kind"] in kind_set
        ]

    def _fetch_conversation_recall_snippets(
        self,
        *,
        conversation_id: str,
        topic: str,
        allow_sensitive: bool,
        max_chars: int,
        fallback_to_recent: bool = True,
    ) -> tuple[str, ...]:
        """Estrae estratti sicuri da *altre* conversazioni salvate localmente (archivio integrale)."""
        if topic == "conversazioni precedenti":
            messages = self._conversations.get_recent_other_messages(
                exclude_conversation_id=conversation_id,
                limit=8,
            )
        else:
            messages = self._conversations.search_messages(
                topic,
                limit=10,
                exclude_conversation_id=conversation_id,
            )
            if not messages and fallback_to_recent:
                messages = self._conversations.get_recent_other_messages(
                    exclude_conversation_id=conversation_id,
                    limit=6,
                )

        snippets: list[str] = []
        used = 0
        for msg in messages:
            if msg.role not in ("user", "assistant"):
                continue
            sensitivity = detect_sensitivity(msg.content)
            if sensitivity == "restricted":
                continue
            if sensitivity == "sensitive" and not allow_sensitive:
                continue
            text = " ".join(msg.content.split())
            # Conserva estratti più ampi intorno alla parola chiave cercata se il messaggio è lunghissimo.
            if len(text) > 600:
                lower_text = text.lower()
                topic_tokens = [
                    t for t in tokenize_for_semantics(topic) if not t.startswith("__") and len(t) >= 3
                ]
                pos = -1
                for tok in topic_tokens:
                    found = lower_text.find(tok.lower())
                    if found != -1:
                        pos = found
                        break
                if pos != -1:
                    start = max(0, pos - 180)
                    end = min(len(text), start + 600)
                    prefix = "..." if start > 0 else ""
                    suffix = "..." if end < len(text) else ""
                    text = f"{prefix}{text[start:end].strip()}{suffix}"
                else:
                    text = text[:597].rstrip() + "..."
            speaker = "Tu" if msg.role == "user" else "JARVIS"
            date_label = msg.created_at[:10] if msg.created_at else "passato"
            line = f"[{date_label} | {speaker}]: {text}"
            if snippets and used + len(line) > max_chars:
                break
            snippets.append(line)
            used += len(line)
        return tuple(snippets)

    async def retrieve_context(self, request: MemoryRetrievalRequest) -> MemoryContext:
        policy = self.get_policy()
        broad_profile = is_broad_profile_recall(request.query)
        recall_topic = detect_recall_query(request.query)
        conv_recall_topic = detect_conversation_recall_query(request.query)
        allow_sensitive = request.include_sensitive or bool(policy.get("allow_sensitive_in_prompt", False))
        policy_max_chars = int(policy.get("max_context_chars", 3200))
        max_chars = max(policy_max_chars, request.max_context_chars) if (recall_topic or conv_recall_topic) else min(policy_max_chars, request.max_context_chars)

        if broad_profile:
            candidates = self._get_broad_profile_memories(
                kinds=request.kinds,
                include_sensitive=allow_sensitive,
                limit=max(request.limit, 32),
            )
        else:
            effective_query = recall_topic or conv_recall_topic or request.query
            effective_limit = max(request.limit, 18) if (recall_topic or conv_recall_topic) else max(request.limit, 10)
            hits = await self.search_hybrid(
                effective_query,
                project_id=request.project_id,
                kinds=request.kinds,
                limit=effective_limit,
                include_sensitive=allow_sensitive,
                include_superseded=bool(recall_topic or conv_recall_topic) or request.include_superseded,
            )
            # Inietta sempre un nucleo compatto di profilo (nome, città, preferenze, progetti chiave)
            # così JARVIS ricorda chi è l'utente anche aprendo una nuova chat con un semplice "Ciao!".
            core_items = self._get_core_profile_memories(
                kinds=request.kinds,
                include_sensitive=allow_sensitive,
                limit=10,
            )
            seen_ids = {item.id for item in hits}
            candidates = list(hits)
            for core_item in core_items:
                if core_item.id not in seen_ids:
                    candidates.append(core_item)
                    seen_ids.add(core_item.id)

        # Recupera anche frammenti originali dall'archivio conversazionale (FTS5) per
        # domande di richiamo esplicito O query tematiche che trovano corrispondenze in vecchie chat.
        snippets: tuple[str, ...] = ()
        memory_budget = max_chars
        if policy.get("save_conversations", True):
            search_topic = conv_recall_topic or recall_topic or request.query
            is_explicit_conv_recall = conv_recall_topic is not None or recall_topic is not None
            snippet_budget = min(1400, max(500, max_chars // 2)) if is_explicit_conv_recall else min(700, max(320, max_chars // 3))
            snippets = self._fetch_conversation_recall_snippets(
                conversation_id=request.conversation_id,
                topic=search_topic,
                allow_sensitive=allow_sensitive,
                max_chars=snippet_budget,
                fallback_to_recent=conv_recall_topic is not None,
            )
            if snippets:
                memory_budget = max(600, max_chars - sum(len(s) + 4 for s in snippets))

        # Applica un budget di caratteri controllato per mantenere il prompt focalizzato.
        selected: list[MemoryRecord] = []
        used = 0
        for item in candidates:
            est = len(item.title) + len(item.content) + 90
            if selected and used + est > memory_budget:
                break
            selected.append(item)
            used += est

        is_recall = recall_topic is not None or broad_profile or conv_recall_topic is not None
        effective_topic = recall_topic or conv_recall_topic
        return MemoryContext(
            items=tuple(selected),
            is_recall_query=is_recall,
            recall_topic=effective_topic,
            is_broad_profile=broad_profile,
            recent_conversation_snippets=snippets,
        )

    def _record_extraction_run(
        self,
        *,
        message_id: str,
        conversation_id: str,
        status: str,
        chunks_total: int,
        chunks_processed: int,
        candidates_found: int,
        memories_saved: int,
        error_message: str | None,
        started_at: str,
    ) -> None:
        try:
            with self._lock:
                self._conn.execute(
                    """
                    INSERT INTO extraction_runs (
                        id, message_id, conversation_id, status,
                        chunks_total, chunks_processed, candidates_found, memories_saved,
                        error_message, started_at, finished_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        message_id,
                        conversation_id,
                        status,
                        chunks_total,
                        chunks_processed,
                        candidates_found,
                        memories_saved,
                        error_message,
                        started_at,
                        utc_now_iso(),
                    ),
                )
                self._conn.commit()
        except Exception:
            logger.warning("Impossibile registrare extraction_run", extra={"event": "extraction_run_log_error"})

    async def record_user_message(
        self,
        *,
        conversation_id: str,
        message_id: str,
        content: str,
        occurred_at: datetime,
        project_id: str | None = None,
        input_mode: str = "text",
        metadata: dict[str, object] | None = None,
    ) -> None:
        policy = self.get_policy()
        if not policy.get("save_conversations", True):
            return
        try:
            await asyncio.to_thread(
                self._conversations.record_user_message,
                conversation_id=conversation_id,
                message_id=message_id,
                content=content,
                occurred_at=occurred_at,
                project_id=project_id,
                input_mode=input_mode,
                metadata=metadata,
            )
        except Exception:
            logger.warning("Salvataggio immediato messaggio utente non riuscito", extra={"event": "conversation_save_error"})

    async def record_assistant_message(
        self,
        *,
        conversation_id: str,
        message_id: str,
        content: str,
        occurred_at: datetime,
        project_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> None:
        policy = self.get_policy()
        if not policy.get("save_conversations", True):
            return
        try:
            await asyncio.to_thread(
                self._conversations.record_assistant_message,
                conversation_id=conversation_id,
                message_id=message_id,
                content=content,
                occurred_at=occurred_at,
                project_id=project_id,
                provider=provider,
                model=model,
                metadata=metadata,
            )
        except Exception:
            logger.warning("Salvataggio immediato risposta JARVIS non riuscito", extra={"event": "conversation_save_error"})

    def process_message_extraction_sync(
        self,
        *,
        message_id: str,
        conversation_id: str,
        content: str,
        occurred_at: datetime | None = None,
        project_id: str | None = None,
        input_mode: str = "text",
    ) -> dict[str, object]:
        """Estrae ricordi dall'INTERO messaggio segmentato e aggiorna lo stato in coda (retry-safe)."""
        started_at = utc_now_iso()
        policy = self.get_policy()
        if not policy.get("auto_learn_enabled", True):
            self._conversations.update_message_extraction(
                message_id, status="skipped", attempts_inc=0, error=None, extracted_count=0
            )
            return {"status": "skipped", "chunks_total": 0, "candidates_found": 0, "memories_saved": 0}

        categories = policy.get("auto_learn_categories", {})
        allow_sensitive = bool(policy.get("allow_sensitive_auto_save", False))
        include_episodic = bool(policy.get("auto_extract_episodic", True))
        seg_chars = int(policy.get("extraction_segment_chars", 1200))

        segments = segment_text_for_extraction(content, max_segment_chars=seg_chars, overlap_sentences=0)
        chunks_total = len(segments)
        chunks_processed = 0
        candidates_found = 0
        memories_saved = 0
        errors: list[str] = []

        pseudo_event = MemoryTurnEvent(
            conversation_id=conversation_id,
            user_message_id=message_id,
            user_content=content,
            assistant_message_id="",
            assistant_content="",
            occurred_at=occurred_at or datetime.now(timezone.utc),
            project_id=project_id,
            input_mode="voice" if input_mode == "voice" else "text",  # type: ignore[arg-type]
        )

        for idx, segment in enumerate(segments):
            try:
                # Per messaggi molto lunghi (> 1 segmento) non saltare frasi interrogative interne.
                candidates = extract_memory_candidates(
                    segment,
                    reference_dt=pseudo_event.occurred_at,
                    project_id=project_id,
                    include_episodic_fallback=include_episodic,
                    max_segment_chars=seg_chars,
                )
                candidates_found += len(candidates)
                for cand in candidates:
                    if isinstance(categories, dict) and not categories.get(cand.kind, True):
                        continue
                    if cand.sensitivity == "restricted":
                        logger.info(
                            "Ricordo automatico ignorato: contenuto ristretto/sensibile rilevato",
                            extra={"event": "memory_skipped_restricted"},
                        )
                        continue
                    if cand.sensitivity == "sensitive" and not allow_sensitive:
                        logger.info(
                            "Ricordo automatico ignorato per policy dati sensibili",
                            extra={"event": "memory_skipped_sensitive"},
                        )
                        continue
                    self._ingest_candidate_sync(cand=cand, event=pseudo_event)
                    memories_saved += 1
                chunks_processed += 1
            except Exception as exc:
                errors.append(f"segmento {idx + 1}: {type(exc).__name__}: {exc}")
                logger.warning(
                    "Errore estrazione segmento memoria",
                    extra={"event": "memory_segment_extract_error", "segment_index": idx},
                )

        if errors and chunks_processed == 0:
            status = "failed"
            err_text = "; ".join(errors)[:500]
        elif errors:
            status = "failed"
            err_text = f"Parziale ({chunks_processed}/{chunks_total}): " + "; ".join(errors)[:420]
        else:
            status = "completed"
            err_text = None

        self._conversations.update_message_extraction(
            message_id,
            status=status,
            attempts_inc=1,
            error=err_text,
            extracted_count=memories_saved,
        )
        self._record_extraction_run(
            message_id=message_id,
            conversation_id=conversation_id,
            status=status,
            chunks_total=chunks_total,
            chunks_processed=chunks_processed,
            candidates_found=candidates_found,
            memories_saved=memories_saved,
            error_message=err_text,
            started_at=started_at,
        )
        return {
            "status": status,
            "chunks_total": chunks_total,
            "chunks_processed": chunks_processed,
            "candidates_found": candidates_found,
            "memories_saved": memories_saved,
            "error": err_text,
        }

    def retry_pending_extractions(self, *, limit: int = 25, max_attempts: int = 5) -> dict[str, int]:
        """Ritenta l'estrazione per i messaggi archiviati rimasti pending o failed."""
        pending = self._conversations.list_pending_extractions(limit=limit, max_attempts=max_attempts)
        retried = 0
        completed = 0
        failed = 0
        saved_memories = 0
        for msg in pending:
            retried += 1
            res = self.process_message_extraction_sync(
                message_id=msg.id,
                conversation_id=msg.conversation_id,
                content=msg.content,
                occurred_at=_parse_dt(msg.created_at),
                input_mode=msg.input_mode,
            )
            if res.get("status") == "completed":
                completed += 1
            elif res.get("status") == "failed":
                failed += 1
            saved_memories += int(res.get("memories_saved") or 0)
        return {
            "retried": retried,
            "completed": completed,
            "failed": failed,
            "memories_saved": saved_memories,
        }

    async def record_turn(self, event: MemoryTurnEvent) -> None:
        policy = self.get_policy()

        # 1. Salvataggio garantito nel database separato della cronologia conversazionale (idempotente).
        if policy.get("save_conversations", True):
            try:
                await asyncio.to_thread(
                    self._conversations.record_turn,
                    conversation_id=event.conversation_id,
                    user_message_id=event.user_message_id,
                    user_content=event.user_content,
                    assistant_message_id=event.assistant_message_id,
                    assistant_content=event.assistant_content,
                    occurred_at=event.occurred_at,
                    project_id=event.project_id,
                    provider=event.provider,
                    model=event.model,
                    input_mode=event.input_mode,
                )
            except Exception:
                logger.warning("Salvataggio conversazione non riuscito", extra={"event": "conversation_save_error"})

        # 2. Estrazione automatica completa e segmentata (se fallisce, il messaggio resta salvato con stato failed).
        try:
            await asyncio.to_thread(
                self.process_message_extraction_sync,
                message_id=event.user_message_id,
                conversation_id=event.conversation_id,
                content=event.user_content,
                occurred_at=event.occurred_at,
                project_id=event.project_id,
                input_mode=event.input_mode,
            )
        except Exception as exc:
            logger.warning("Estrazione automatica memoria non riuscita", extra={"event": "memory_extract_error"})
            try:
                self._conversations.update_message_extraction(
                    event.user_message_id,
                    status="failed",
                    attempts_inc=1,
                    error=f"{type(exc).__name__}: {exc}"[:500],
                    extracted_count=0,
                )
            except Exception:
                pass

    def _ingest_candidate_sync(self, *, cand, event: MemoryTurnEvent) -> None:
        with self._lock:
            existing_rows = self._conn.execute(
                """
                SELECT * FROM memories
                WHERE status = 'active' AND (normalized_key = ? OR kind = ?)
                ORDER BY updated_at DESC
                LIMIT 100
                """,
                (cand.normalized_key, cand.kind),
            ).fetchall()

        supersede_id: str | None = None
        contradiction_target_id: str | None = None

        for row in existing_rows:
            existing_key = str(row["normalized_key"])
            existing_content = str(row["content"])
            sim = _jaccard_tokens(cand.content, existing_content)

            # Slot univoco (es. nome, città, ruolo): stesso slot con valore diverso -> aggiornamento.
            if cand.normalized_key.startswith("slot:") and existing_key == cand.normalized_key:
                if sim >= 0.85 or existing_content.lower().strip() == cand.content.lower().strip():
                    # Duplicato: aumenta leggermente l'affidabilità senza creare copia.
                    self.update_memory(
                        str(row["id"]),
                        confidence=min(0.99, float(row["confidence"]) + 0.02),
                    )
                    return
                supersede_id = str(row["id"])
                contradiction_target_id = str(row["id"])
                break

            # Stessa chiave normalizzata / quasi duplicato.
            if existing_key == cand.normalized_key or sim >= 0.82:
                existing_polarity = detect_polarity(existing_content)
                if existing_polarity != cand.polarity:
                    supersede_id = str(row["id"])
                    contradiction_target_id = str(row["id"])
                    break
                # Conferma ricordo già presente.
                self.update_memory(
                    str(row["id"]),
                    confidence=min(0.99, float(row["confidence"]) + 0.02),
                    importance=max(float(row["importance"]), cand.importance),
                )
                return

        created = self.create_memory_sync(
            kind=cand.kind,
            title=cand.title,
            content=cand.content,
            source=f"Conversazione automatica ({event.conversation_id[:8]})",
            epistemic_status=cand.epistemic_status,
            confidence=cand.confidence,
            importance=cand.importance,
            sensitivity=cand.sensitivity,
            project_id=event.project_id,
            conversation_id=event.conversation_id,
            source_message_id=event.user_message_id,
            event_date=cand.event_date,
            valid_until=cand.valid_until,
            tags=cand.tags,
            normalized_key=cand.normalized_key,
            supersedes_id=supersede_id,
            auto_link=True,
        )

        if contradiction_target_id:
            self.create_link(
                source_id=created.id,
                target_id=contradiction_target_id,
                relation="contradicts",
                weight=0.95,
                reason="Rilevato aggiornamento o contraddizione con un ricordo precedente",
            )

    # --- Backup, Ripristino, Integrità ed Export/Import ---

    def _maybe_startup_backup(self) -> None:
        backups = self.list_backups()
        if not backups:
            self.create_backup(reason="startup")
            return
        latest = backups[0]
        try:
            age_hours = (
                datetime.now(timezone.utc)
                - datetime.fromtimestamp(latest["modified_ts"], tz=timezone.utc)
            ).total_seconds() / 3600.0
            if age_hours >= 24.0:
                self.create_backup(reason="daily")
        except Exception:
            pass

    def create_backup(self, *, reason: str = "manual") -> Path:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        safe_reason = "".join(ch for ch in reason if ch.isalnum() or ch == "_")[:24] or "manual"
        mem_target = self._backups_dir / f"{_BACKUP_FILENAME_PREFIX}{stamp}_{safe_reason}.db"
        with self._lock:
            dest = sqlite3.connect(str(mem_target))
            try:
                self._conn.backup(dest)
            finally:
                dest.close()

        # Backup coordinato del DB conversazioni.
        conv_target = self._backups_dir / f"jarvis_conversations_{stamp}_{safe_reason}.db"
        try:
            self._conversations.backup_to(conv_target)
        except Exception:
            pass

        self._prune_backups()
        return mem_target

    def _prune_backups(self) -> None:
        policy = self.get_policy()
        retention = max(1, int(policy.get("backup_retention", 10)))
        mem_files = sorted(
            self._backups_dir.glob(f"{_BACKUP_FILENAME_PREFIX}*.db"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in mem_files[retention:]:
            try:
                old.unlink()
            except OSError:
                pass
        conv_files = sorted(
            self._backups_dir.glob("jarvis_conversations_*.db"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in conv_files[retention:]:
            try:
                old.unlink()
            except OSError:
                pass

    def list_backups(self) -> list[dict[str, object]]:
        items: list[dict[str, object]] = []
        for p in sorted(
            self._backups_dir.glob(f"{_BACKUP_FILENAME_PREFIX}*.db"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        ):
            st = p.stat()
            items.append(
                {
                    "name": p.name,
                    "size_bytes": st.st_size,
                    "modified_ts": st.st_mtime,
                    "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                }
            )
        return items

    def restore_backup(self, backup_name: str) -> dict[str, object]:
        safe_name = Path(backup_name).name
        if safe_name != backup_name or not safe_name.startswith(_BACKUP_FILENAME_PREFIX):
            raise ValueError("Nome backup non valido.")
        src_path = (self._backups_dir / safe_name).resolve()
        if src_path.parent != self._backups_dir.resolve() or not src_path.is_file():
            raise FileNotFoundError("File di backup non trovato.")

        # Backup di sicurezza dello stato corrente prima del ripristino.
        self.create_backup(reason="pre_restore")

        with self._lock:
            src_conn = sqlite3.connect(str(src_path))
            try:
                check = src_conn.execute("PRAGMA integrity_check").fetchone()
                if not check or str(check[0]).lower() != "ok":
                    raise ValueError("Il file di backup selezionato non ha superato il controllo di integrità.")
                src_conn.backup(self._conn)
            finally:
                src_conn.close()
            self._has_fts5 = apply_memory_migrations(self._conn)

        return {"restored": safe_name, "integrity": self.check_integrity()}

    def check_integrity(self) -> dict[str, object]:
        with self._lock:
            mem_row = self._conn.execute("PRAGMA integrity_check").fetchone()
            mem_status = str(mem_row[0]) if mem_row else "unknown"
            ver_row = self._conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
            schema_version = int(ver_row[0]) if ver_row and ver_row[0] is not None else MEMORY_SCHEMA_VERSION
        conv_status = self._conversations.integrity_check()
        return {
            "memory_db": mem_status,
            "conversations_db": conv_status,
            "ok": mem_status.lower() == "ok" and conv_status.lower() == "ok",
            "schema_version": schema_version,
            "fts5_enabled": self._has_fts5,
        }

    def get_stats(self) -> dict[str, object]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT kind, status, COUNT(*) AS cnt FROM memories GROUP BY kind, status"
            ).fetchall()
            links_cnt = int(self._conn.execute("SELECT COUNT(*) FROM memory_links").fetchone()[0])
            emb_cnt = int(self._conn.execute("SELECT COUNT(*) FROM memory_embeddings").fetchone()[0])
            total_active = 0
            total_superseded = 0
            by_kind: dict[str, int] = {k: 0 for k in ALL_MEMORY_KINDS}
            for r in rows:
                cnt = int(r["cnt"])
                if r["status"] == "active":
                    total_active += cnt
                    by_kind[str(r["kind"])] = by_kind.get(str(r["kind"]), 0) + cnt
                elif r["status"] == "superseded":
                    total_superseded += cnt

        convs = self._conversations.list_conversations(limit=2000)
        return {
            "data_dir": str(self._data_dir),
            "memory_db_path": str(self._db_path),
            "conversations_db_path": str(self._conversations.db_path),
            "backups_dir": str(self._backups_dir),
            "total_active": total_active,
            "total_superseded": total_superseded,
            "total_links": links_cnt,
            "total_embeddings": emb_cnt,
            "total_conversations": len(convs),
            "by_kind": by_kind,
            "fts5_enabled": self._has_fts5,
            "embedding": self._embedder.active_provider_info(),
            "integrity": self.check_integrity(),
            "backup_count": len(self.list_backups()),
            "extraction_stats": self._conversations.get_extraction_stats(),
            "experience_stats": self._experiences.get_stats(),
        }

    def export_data(self, *, include_conversations: bool = True) -> dict[str, object]:
        with self._lock:
            memories = [dict(r) for r in self._conn.execute("SELECT * FROM memories ORDER BY created_at ASC").fetchall()]
            links = [dict(r) for r in self._conn.execute("SELECT * FROM memory_links ORDER BY created_at ASC").fetchall()]
        payload: dict[str, object] = {
            "format": "jarvis-memory-export",
            "schema_version": MEMORY_SCHEMA_VERSION,
            "exported_at": utc_now_iso(),
            "policy": self.get_policy(),
            "memories": memories,
            "links": links,
            "experiences_export": self._experiences.export_all(),
        }
        if include_conversations:
            payload["conversations_export"] = self._conversations.export_all()
        return payload

    def import_data(self, payload: dict[str, object], *, replace: bool = False) -> dict[str, int]:
        if payload.get("format") not in (None, "jarvis-memory-export"):
            raise ValueError("Formato file di importazione non riconosciuto.")
        memories = payload.get("memories")
        links = payload.get("links")
        if not isinstance(memories, list):
            raise ValueError("Il file di importazione deve contenere una lista 'memories'.")

        if replace:
            self.create_backup(reason="pre_import_replace")

        imported_memories = 0
        imported_links = 0
        now = utc_now_iso()
        with self._lock:
            if replace:
                self._conn.execute("DELETE FROM memory_links")
                self._conn.execute("DELETE FROM memory_embeddings")
                self._conn.execute("DELETE FROM memories")

            for item in memories:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                content = str(item.get("content") or "").strip()
                if not title or not content:
                    continue
                mem_id = str(item.get("id") or uuid.uuid4())
                kind = str(item.get("kind") or "personal")
                if kind not in ALL_MEMORY_KINDS:
                    kind = "personal"
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO memories (
                        id, kind, title, content, normalized_key, source,
                        epistemic_status, confidence, importance, sensitivity, status,
                        project_id, conversation_id, source_message_id,
                        supersedes_id, superseded_by_id,
                        valid_from, valid_until, event_date,
                        tags_json, access_count, last_accessed_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        mem_id,
                        kind,
                        title[:200],
                        content,
                        str(item.get("normalized_key") or normalize_key(kind, title)),
                        str(item.get("source") or "Importazione"),
                        str(item.get("epistemic_status") or "stated_fact"),
                        max(0.0, min(1.0, float(item.get("confidence", 0.8)))),
                        max(0.0, min(1.0, float(item.get("importance", 0.6)))),
                        str(item.get("sensitivity") or "normal"),
                        str(item.get("status") or "active"),
                        item.get("project_id"),
                        item.get("conversation_id"),
                        item.get("source_message_id"),
                        item.get("supersedes_id"),
                        item.get("superseded_by_id"),
                        item.get("valid_from"),
                        item.get("valid_until"),
                        item.get("event_date"),
                        str(item.get("tags_json") or json.dumps(item.get("tags") or [])),
                        int(item.get("access_count") or 0),
                        item.get("last_accessed_at"),
                        str(item.get("created_at") or now),
                        str(item.get("updated_at") or now),
                    ),
                )
                imported_memories += 1

            if isinstance(links, list):
                for lnk in links:
                    if not isinstance(lnk, dict):
                        continue
                    src = lnk.get("source_id")
                    tgt = lnk.get("target_id")
                    if not src or not tgt:
                        continue
                    res = self._create_link_locked(
                        source_id=str(src),
                        target_id=str(tgt),
                        relation=lnk.get("relation") or "related_to",  # type: ignore[arg-type]
                        weight=float(lnk.get("weight", 0.7)),
                        reason=lnk.get("reason"),
                    )
                    if res is not None:
                        imported_links += 1

            self._conn.commit()

        # Rigenera embeddings fallback per i ricordi importati.
        for rec in self.list_memories(include_superseded=True, include_sensitive=True, limit=1000):
            self._store_embedding_fallback(rec.id, f"{rec.title}\n{rec.content}")

        imported_messages = 0
        conv_export = payload.get("conversations_export")
        if isinstance(conv_export, dict):
            imported_messages = self._conversations.import_all(conv_export, replace=replace)

        imported_experiences = 0
        exp_export = payload.get("experiences_export")
        if isinstance(exp_export, dict):
            imported_experiences = self._experiences.import_all(exp_export, replace=replace)

        return {
            "imported_memories": imported_memories,
            "imported_links": imported_links,
            "imported_messages": imported_messages,
            "imported_experiences": imported_experiences,
        }
