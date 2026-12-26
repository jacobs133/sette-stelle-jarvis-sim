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

        # 5. Separazione conversazioni e integrità (conv-1, conv-2, conv-4 hanno turni salvati)
        assert len(manager.conversations.list_conversations()) == 3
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


def test_italian_short_and_compound_extraction() -> None:
    short_city = extract_memory_candidates("Vivo a Roma")
    assert any(c.normalized_key == "slot:user_city" for c in short_city)

    short_name = extract_memory_candidates("Sono Luca")
    assert any(c.normalized_key == "slot:user_name" for c in short_name)

    # Non deve catturare aggettivi comuni come nome utente.
    assert extract_memory_candidates("Sono stanco oggi") == []

    compound = extract_memory_candidates("Mi chiamo Marco e vivo a Milano")
    keys = {c.normalized_key for c in compound}
    assert "slot:user_name" in keys
    assert "slot:user_city" in keys

    extra = extract_memory_candidates(
        "Ho 25 anni. Il mio colore preferito è il blu. Ricordati che devo chiamare Paolo."
    )
    extra_keys = {c.normalized_key for c in extra}
    assert "slot:user_age" in extra_keys
    assert any(k.startswith("slot:fav:") for k in extra_keys)
    assert any(k.startswith("explicit:") for k in extra_keys)


def test_cross_conversation_persistence_and_broad_recall(tmp_path: Path) -> None:
    from app.memory.extractor import detect_conversation_recall_query, is_broad_profile_recall

    assert is_broad_profile_recall("Cosa sai di me?") is True
    assert is_broad_profile_recall("Chi sono?") is True
    assert detect_conversation_recall_query("Di cosa abbiamo parlato nell'altra chat?") is not None

    # Sessione 1: salva profilo e conversazione.
    m1 = SQLiteMemoryManager(data_dir=tmp_path)
    try:
        asyncio.run(
            m1.record_turn(
                MemoryTurnEvent(
                    conversation_id="chat-1",
                    user_message_id="u1",
                    user_content="Mi chiamo Marco e vivo a Milano. Ho 28 anni. Il mio colore preferito è il verde.",
                    assistant_message_id="a1",
                    assistant_content="Piacere Marco, ricorderò tutto!",
                    occurred_at=datetime.now(timezone.utc),
                )
            )
        )
        asyncio.run(
            m1.record_turn(
                MemoryTurnEvent(
                    conversation_id="chat-1",
                    user_message_id="u2",
                    user_content="Ricorda che la mia password è SegretoNonSalvare99!",
                    assistant_message_id="a2",
                    assistant_content="Non salverò password.",
                    occurred_at=datetime.now(timezone.utc),
                )
            )
        )
    finally:
        m1.close()

    # Sessione 2: nuova istanza (simula riavvio app) e nuova chat.
    m2 = SQLiteMemoryManager(data_dir=tmp_path)
    try:
        # 1. Domanda ampia "Cosa sai di me?"
        broad = asyncio.run(
            m2.retrieve_context(MemoryRetrievalRequest(conversation_id="chat-2", query="Cosa sai di me?"))
        )
        assert broad.is_recall_query is True
        assert broad.is_broad_profile is True
        joined = " ".join(m.content for m in broad.items)
        assert "Marco" in joined
        assert "Milano" in joined
        assert "28 anni" in joined
        assert "verde" in joined
        assert "SegretoNonSalvare99" not in joined

        # 2. Nuova chat con semplice saluto: nucleo profilo comunque presente.
        hello = asyncio.run(
            m2.retrieve_context(MemoryRetrievalRequest(conversation_id="chat-3", query="Ciao!"))
        )
        hello_joined = " ".join(m.content for m in hello.items)
        assert "Marco" in hello_joined
        assert "Milano" in hello_joined

        # 3. Richiamo di conversazioni precedenti (esclude chat corrente e filtra segreti).
        prev_chat = asyncio.run(
            m2.retrieve_context(
                MemoryRetrievalRequest(
                    conversation_id="chat-4",
                    query="Di cosa abbiamo parlato nell'altra chat?",
                )
            )
        )
        assert len(prev_chat.recent_conversation_snippets) >= 1
        snippets_joined = " ".join(prev_chat.recent_conversation_snippets)
        assert "Marco" in snippets_joined
        assert "SegretoNonSalvare99" not in snippets_joined
    finally:
        m2.close()
