# JARVIS V4 – Memoria Personale Avanzata

## Dove vengono salvati i dati

Tutti i dati restano in locale sotto `%LOCALAPPDATA%\JARVIS\` (separati dalla cartella di installazione dell'app, quindi mai rimossi da aggiornamenti o reinstallazioni):

- `database\jarvis_memory.db` — Memoria personale strutturata, collegamenti semantici (`memory_links`), vettori di embedding (`memory_embeddings`), impostazioni/policy (`memory_settings`), indice testuale `memories_fts` (SQLite FTS5 con tokenizer `unicode61 remove_diacritics 2`) e tabella `schema_migrations`.
- `database\jarvis_conversations.db` — Cronologia conversazionale persistente e separata (`conversations`, `messages`, `messages_fts`).
- `memory\backups\` — Backup online automatici a rotazione (avvio giornaliero e prima di ogni cancellazione categoria, wipe, ripristino o import in sostituzione).
- `memory\embeddings\` — Cartella dedicata a eventuali cache locali future.

## Categorie e stato epistemico

- Categorie: `personal`, `preference`, `project`, `conversational`, `semantic`, `temporal`, `procedural`, `episodic`, `working`.
- Natura del ricordo (`epistemic_status`): `stated_fact`, `preference`, `inference`, `hypothesis`, `temporary`.
- Stato (`status`): `active` (attuale) oppure `superseded` (storico sostituito da un ricordo più recente).
- Sensibilità (`sensitivity`): `normal`, `sensitive` (bloccato dal salvataggio/prompt automatico per default), `restricted` (password, token, IBAN, chiavi private — sempre bloccati dall'auto-salvataggio).

## Apprendimento automatico e contraddizioni

- Dopo ogni turno completato `ChatService` invoca `SQLiteMemoryManager.record_turn()`.
- Estrazione conservativa basata su regole italiane/inglesi: cattura dichiarazioni esplicite (`ricorda che...`), identità, città, ruolo, preferenze positive/negative, abitudini, obiettivi, decisioni di progetto, scadenze/date e ipotesi temporanee.
- Deduplicazione tramite chiave normalizzata e similarità Jaccard sui token semantici.
- Rilevamento contraddizioni: uno stesso slot personale (es. nome/città/ruolo) o una polarità opposta marca il vecchio ricordo come `superseded`, valorizza `supersedes_id`/`superseded_by_id` e aggiunge un link `contradicts`.
- Ogni nuovo ricordo viene collegato automaticamente fino a 3 ricordi attivi affini (`related_to` o `part_of_project`).

## Ricerca ibrida e richiamo conversazionale

- Combina BM25 full-text (SQLite FTS5), cosine similarity su embeddings locali, importanza, recenza/scadenza, bonus progetto ed espansione a 1 hop nel grafo dei collegamenti.
- Embeddings locali pluggable (`CompositeEmbeddingProvider`): usa automaticamente modelli neurali Ollama locali (`nomic-embed-text`, `mxbai-embed-large`, `bge-m3`, `all-minilm`) se presenti; altrimenti usa il vettorizzatore locale pure-Python a 256 dimensioni con sinonimi/radici italiane (zero PyTorch, zero dipendenze pesanti).
- Rispetta un budget massimo di caratteri (`max_context_chars`, default 2400) per non inondare mai il prompt.
- Riconosce comandi naturali come `"Cosa ricordi di..."`, `"Cosa sai su..."`, `"Ricordi cosa abbiamo deciso per..."`.

## Protezione, export e backup

- Backup automatico giornaliero e pre-operazione distruttiva tramite `sqlite3.Connection.backup()`.
- Ripristino sicuro con `PRAGMA integrity_check` preventivo.
- Esportazione e importazione JSON (modalità unione o sostituzione).
- Endpoint REST sotto `/api/v1/memory/*` integrati nella sezione **Memoria** dell'app.
