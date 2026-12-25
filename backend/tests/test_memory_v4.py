"""Test unitari per JARVIS Advanced Personal Memory (V4)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

from app.memory.base import MemoryRetrievalRequest, MemoryTurnEvent
from app.memory.extractor import detect_recall_query, detect_sensitivity, extract_memory_candidates
from app.memory.sqlite_manager import SQLiteMemoryManager


def test_sensitivity_detection() -> None:
    assert detect_sensitivity("La mia password è SuperSegreta123") == "restricted"
    assert detect_sensitivity("Token sk-1234567890abcdefghijklmnop") == "restricted"
    assert detect_sensitivity("Il mio codice fiscale è RSSMRA80A01H501U") == "sensitive"
    assert detect_sensitivity("Preferisco usare TypeScript per il frontend") == "normal"


def test_extractor_and_recall_query() -> None:
    cands = extract_memory_candidates(
        "Mi chiamo Marco. Preferisco risposte brevi e tecniche. Entro il 2027-01-15 devo consegnare il prototipo."
    )
    kinds = {c.kind for c in cands}
    assert "personal" in kinds
    assert "preference" in kinds
    assert "temporal" in kinds
    assert detect_recall_query("Cosa ricordi del progetto JARVIS?") == "progetto JARVIS"
    assert detect_recall_query("Come va oggi?") is None


def test_sqlite_memory_crud_contradiction_backup_and_recall(tmp_path: Path) -> None:
    manager = SQLiteMemoryManager(data_dir=tmp_path)
    try:
        # 1. Ingestion automatica con nome iniziale
        asyncio.run(
            manager.record_turn(
                MemoryTurnEvent(
                    conversation_id="conv-1",
                    user_message_id="u1",
                    user_content="Mi chiamo Luca. Vivo a Roma. Preferisco Python.",
                    assistant_message_id="a1",
                    assistant_content="Perfetto Luca, terrò a mente le tue preferenze.",
                    occurred_at=datetime.now(timezone.utc),
                    project_id="jarvis",
                )
            )
        )
        items = manager.list_memories(include_superseded=False)
        assert len(items) >= 3

        # 2. Contraddizione / aggiornamento slot univoco (città)
        asyncio.run(
            manager.record_turn(
                MemoryTurnEvent(
                    conversation_id="conv-2",
                    user_message_id="u2",
                    user_content="Vivo a Milano.",
                    assistant_message_id="a2",
                    assistant_content="Aggiornato!",
                    occurred_at=datetime.now(timezone.utc),
                )
            )
        )
        all_items = manager.list_memories(include_superseded=True)
        superseded = [m for m in all_items if m.status == "superseded"]
        assert len(superseded) >= 1
        assert any("contradicts" == lnk.relation for lnk in manager.list_all_links())

        # 3. Ricerca ibrida / richiamo conversazionale
        ctx = asyncio.run(
            manager.retrieve_context(
                MemoryRetrievalRequest(conversation_id="conv-3", query="Cosa ricordi di Milano?")
            )
        )
        assert ctx.is_recall_query is True
        assert any("Milano" in m.content for m in ctx.items)

        # 4. Blocco dati ristretti
        asyncio.run(
            manager.record_turn(
                MemoryTurnEvent(
                    conversation_id="conv-4",
                    user_message_id="u4",
                    user_content="Ricorda che la mia password è NonSalvare123!",
                    assistant_message_id="a4",
                    assistant_content="Non salverò password.",
                    occurred_at=datetime.now(timezone.utc),
                )
            )
        )
        assert not any("NonSalvare123" in m.content for m in manager.list_memories())

        # 5. Separazione conversazioni e integrità
        assert len(manager.conversations.list_conversations()) == 4
        integrity = manager.check_integrity()
        assert integrity["ok"] is True

        # 6. Backup e ripristino
        backup_path = manager.create_backup(reason="unit_test")
        assert backup_path.is_file()
        exported = manager.export_data()
        manager.wipe_all(include_conversations=False)
        assert manager.list_memories() == []
        res = manager.import_data(exported, replace=True)
        assert res["imported_memories"] >= 3
        restore_res = manager.restore_backup(backup_path.name)
        assert restore_res["integrity"]["ok"] is True
    finally:
        manager.close()
