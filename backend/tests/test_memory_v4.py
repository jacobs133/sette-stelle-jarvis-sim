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


def test_long_messages_segmentation_full_archive_and_retry(tmp_path: Path) -> None:
    from app.memory.extractor import segment_text_for_extraction

    # 1. Segmentazione non perde caratteri su testo oltre 50.000 char.
    filler_sentences = [
        f"Nel paragrafo numero {i} ho verificato la temperatura ambientale del laboratorio e annotato il valore."
        for i in range(1, 560)
    ]
    tail_fact = "Sto lavorando al progetto Autopia e il mio cane si chiama Thor."
    huge_message = " ".join(filler_sentences) + " " + tail_fact
    assert len(huge_message) > 50_000

    segments = segment_text_for_extraction(huge_message, max_segment_chars=1200)
    assert len(segments) > 20
    # Ogni parola chiave iniziale e finale deve restare presente nei segmenti.
    rejoined = " ".join(segments)
    assert "paragrafo numero 1 " in rejoined
    assert "progetto Autopia" in rejoined
    assert "Thor" in rejoined

    # 2. Messaggio breve (3 frasi) + 30 frasi con fatto cruciale in fondo + più argomenti.
    thirty_sentences = (
        " ".join(
            f"Oggi al minuto {i} ho controllato un dettaglio di routine della scrivania."
            for i in range(1, 30)
        )
        + " Lavoro al progetto Autopia usando Rust e FastAPI. Preferisco il tè verde. Entro il 2027-03-20 devo chiudere il prototipo."
    )

    m1 = SQLiteMemoryManager(data_dir=tmp_path)
    try:
        asyncio.run(
            m1.record_turn(
                MemoryTurnEvent(
                    conversation_id="conv-long",
                    user_message_id="u-huge",
                    user_content=huge_message,
                    assistant_message_id="a-huge",
                    assistant_content="Ricevuto integralmente.",
                    occurred_at=datetime.now(timezone.utc),
                    input_mode="voice",
                )
            )
        )
        asyncio.run(
            m1.record_turn(
                MemoryTurnEvent(
                    conversation_id="conv-30",
                    user_message_id="u-30",
                    user_content=thirty_sentences,
                    assistant_message_id="a-30",
                    assistant_content="Perfetto, memorizzato tutto.",
                    occurred_at=datetime.now(timezone.utc),
                )
            )
        )
        asyncio.run(
            m1.record_turn(
                MemoryTurnEvent(
                    conversation_id="conv-3",
                    user_message_id="u-3",
                    user_content="Mi chiamo Elena. Abito a Torino. Amo il caffè espresso.",
                    assistant_message_id="a-3",
                    assistant_content="Ciao Elena!",
                    occurred_at=datetime.now(timezone.utc),
                )
            )
        )

        # Il testo originale > 50k deve essere archiviato integralmente senza troncamento.
        stored_huge = m1.conversations.get_message("u-huge")
        assert stored_huge is not None
        assert len(stored_huge.content) == len(huge_message)
        assert stored_huge.content == huge_message
        assert stored_huge.input_mode == "voice"
        assert stored_huge.extraction_status == "completed"

        # Verifica che il fatto cruciale alla fine del messaggio da 30 frasi sia stato estratto.
        all_mem = m1.list_memories(include_superseded=False)
        joined_mem = " ".join(m.content for m in all_mem)
        assert "Autopia" in joined_mem
        assert "tè verde" in joined_mem.lower()
        assert "2027-03-20" in joined_mem
        assert "Elena" in joined_mem
        assert "Torino" in joined_mem

        # 3. Simula fallimento dell'estrazione: il messaggio DEVE essere comunque salvato e ritentabile.
        m1.conversations.record_user_message(
            conversation_id="conv-retry",
            message_id="u-retry",
            content="Sto sviluppando il progetto Nebula con mio fratello Marco.",
            input_mode="text",
        )
        m1.conversations.update_message_extraction(
            "u-retry",
            status="failed",
            attempts_inc=1,
            error="Timeout simulato",
            extracted_count=0,
        )
        failed_msg = m1.conversations.get_message("u-retry")
        assert failed_msg is not None
        assert failed_msg.extraction_status == "failed"
        assert "Nebula" in failed_msg.content

        retry_res = m1.retry_pending_extractions(limit=20)
        assert retry_res["retried"] >= 1
        assert retry_res["completed"] >= 1
        assert retry_res["failed"] == 0
        retried_msg = m1.conversations.get_message("u-retry")
        assert retried_msg is not None
        assert retried_msg.extraction_status == "completed"
    finally:
        m1.close()

    # 4. Simula riavvio completo e verifica richiamo cross-conversazione per argomento ("Autopia").
    m2 = SQLiteMemoryManager(data_dir=tmp_path)
    try:
        ctx = asyncio.run(
            m2.retrieve_context(
                MemoryRetrievalRequest(
                    conversation_id="conv-new",
                    query="Cosa ti avevo raccontato riguardo al progetto Autopia?",
                )
            )
        )
        combined = " ".join(m.content for m in ctx.items) + " " + " ".join(
            ctx.recent_conversation_snippets
        )
        assert "Autopia" in combined

        stats = m2.get_extraction_stats() if hasattr(m2, "get_extraction_stats") else m2.get_stats()["extraction_stats"]
        assert stats["failed"] == 0
        assert stats["completed"] >= 3
    finally:
        m2.close()

