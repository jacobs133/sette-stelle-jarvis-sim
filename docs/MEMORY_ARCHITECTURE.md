# Architettura — JARVIS Personal Memory (Progetto)

Questo documento definisce l'architettura del futuro **Memory System** locale e persistente. **Non è ancora implementato in Fase 1**, ma il backend espone già la porta `MemoryManager` in `backend/app/memory/base.py` cablata in `ChatService`.

## Principi fondamentali

- **Locale e privato:** nessuna trasmissione obbligatoria di dati personali a servizi cloud.
- **Controllo dell'utente:** ogni ricordo deve essere ispezionabile, modificabile, esportabile ed eliminabile.
- **Trasparenza epistemica:** distinzione esplicita tra fatti dichiarati (`stated_fact`), deduzioni (`inference`) e ipotesi (`hypothesis`).
- **Evoluzione senza riscritture:** `ChatService`, `ModelProvider` e gli endpoint `/api/v1/chat` restano invariati quando si sostituisce `NoOpMemoryManager` con l'implementazione persistente.

## Le 6 categorie di memoria

| Categoria (`kind`) | Ruolo | Durata / scoping tipico |
| --- | --- | --- |
| `episodic` | Conversazioni ed eventi con riferimenti temporali | Cronologica, legata a `conversation_id` e `occurred_at` |
| `semantic` | Fatti, conoscenze e relazioni stabili tra informazioni | Lungo termine, con provenienza e `confidence` |
| `preference` | Preferenze personali e modalità di interazione | Lungo termine, priorità alta nel contesto |
| `project` | Contesto persistente dei progetti (`project_id`) | Lungo termine, filtrata per progetto attivo |
| `procedural` | Procedure e modalità operative apprese | Lungo termine, riusabile tra compiti |
| `working` | Contesto temporaneo della conversazione corrente | Breve termine / sessione attiva |

## Struttura di un ricordo (`MemoryRecord`)

Ogni ricordo conserva:
- `id`, `kind`, `title`, `content`
- `source` (provenienza: es. messaggio utente, import manuale, verifica)
- `epistemic_status`: `stated_fact` | `inference` | `hypothesis`
- `confidence`: valore reale `0.0–1.0`
- `sensitivity`: `normal` | `sensitive` | `restricted`
- `project_id` e `conversation_id` (opzionali)
- `supersedes_id` (riferimento al ricordo precedente sostituito quando l'utente corregge un'informazione)
- `created_at` e `updated_at`

## Pipeline di gestione prevista (fasi successive)

1. **Recupero automatico (`retrieve_context`)**
   - Ricerca ibrida locale: **SQLite FTS5** (full-text veloce) + indice vettoriale locale (ricerca semantica con embedding locali su Ollama/CPU-GPU).
   - Filtro privacy: i ricordi `restricted` non entrano mai automaticamente nel prompt; quelli `sensitive` solo con consenso esplicito (`include_sensitive=True`).
   - Ranking che privilegia preferenze, contesto di progetto attivo, affidabilità e freschezza.
2. **Ingestione e riconciliazione (`record_turn` / job asincrono)**
   - Estrazione di candidati dalla conversazione appena conclusa.
   - Confronto con la memoria esistente per classificare ogni candidato come:
     - **nuovo** → inserimento con `epistemic_status` e `confidence`;
     - **duplicato** → nessuna copia ridondante, eventuale aggiornamento di `updated_at`/conferma;
     - **contraddittorio / correzione** → creazione di un nuovo ricordo con `supersedes_id` collegato al precedente (storico preservato e leggibile, senza sovrascritture silenziose).
3. **Protezione delle informazioni sensibili**
   - Classificazione locale prima dell'archiviazione e dell'iniezione nel prompt.
   - Nessun contenuto di memoria nei log tecnici.
   - Futuri backup locali cifrati.
4. **Controllo utente (API future `/api/v1/memories`)**
   - Lettura filtrata per categoria, progetto, stato epistemico e ricerca ibrida.
   - Creazione, modifica manuale e risoluzione esplicita di conflitti.
   - Esportazione portabile (JSON/Markdown) ed eliminazione definitiva con conferma.

## Punto di aggancio già predisposto nel backend

- `backend/app/memory/base.py`: contratto astratto `MemoryManager` + `NoOpMemoryManager` (attivo in Fase 1, `persistent=False`).
- `backend/app/services/chat.py`: `ChatService` riceve `memory_manager` tramite dependency injection; richiama `retrieve_context()` prima della generazione e `record_turn()` dopo la risposta.
- `backend/app/main.py`: `create_app(..., memory_manager=...)` consente di inserire la futura `SQLiteMemoryManager` senza toccare le route né `ModelProvider`.
- `backend/app/schemas/chat.py`: `ChatRequest` supporta già `conversation_id`, `project_id` (opzionale) e `history` con ruoli `system`/`user`/`assistant`.

## Allineamento futuro con il frontend

Il contratto attuale in `src/lib/jarvis/contracts.ts` definisce 4 categorie demo (`Working`, `Episodic`, `Semantic`, `Procedural`). Quando inizierà la fase di implementazione del Memory System andranno aggiunte `Preference` e `Project`, oltre ai metadati `epistemicStatus`, `confidence`, `sensitivity` e `supersedesId`.
