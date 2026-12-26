# JARVIS v0.3.0 — Intelligent Model Router

Architettura locale, vendor-agnostic e privacy-first per selezionare automaticamente il modello AI locale più adatto a ogni richiesta conversazionale o vocale.

## Componenti backend (`backend/app/routing/`)

- `base.py`: contratti condivisi (`TaskCategory`, `RouterMode`, `InputMode`, `HardwareSnapshot`, `ModelProfile`, `TaskClassification`, `ModelCandidateScore`, `RouterConfig`, `RoutingDecision`, `RoutingLogEntry`, `DiscoverySnapshot`) e porte astratte (`HardwareMonitor`, `ModelDiscoveryProvider`) pronte per future estensioni (multimodalità, strumenti, agenti, provider alternativi come `llama.cpp`, `vLLM`, `LM Studio`).
- `discovery.py`: `OllamaModelDiscovery` interroga dinamicamente `GET /api/tags` e (se disponibile) `GET /api/ps` con cache TTL configurabile (`15 s`). Esclude i modelli solo-embedding, non usa liste hardcoded e non esegue download automatici.
- `hardware.py`: `LocalHardwareMonitor` rileva RAM, CPU e GPU/VRAM in modo vendor-agnostic (`psutil` se installato, altrimenti `GlobalMemoryStatusEx` su Windows o `/proc/meminfo` + `/proc/stat` su Linux; `nvidia-smi` opzionale senza finestra console su Windows). Se la telemetria manca, degrada con `detection_source = "unavailable"` senza bloccare il routing.
- `classifier.py`: `classify_task(...)` classifica localmente in `< 1 ms` (senza un secondo LLM) su **11 categorie**:
  1. `simple_conversation`
  2. `general_knowledge`
  3. `complex_reasoning`
  4. `mathematics`
  5. `programming`
  6. `code_analysis`
  7. `summarization`
  8. `memory_recall`
  9. `creative_writing`
  10. `technical_analysis`
  11. `multistep_tasks`
- `selector.py`: `ModelSelectionEngine` valuta `task_fit`, `quality`, `reasoning`, `context_fit`, `hardware_fit`, `latency` e `stickiness_bonus` (modello già in VRAM o usato per ultimo). Gestisce 4 modalità:
  - `auto` (default): bilancia complessità, preferenza utente (`speed_quality_bias`), specializzazione del task e priorità velocità per input vocale.
  - `speed`: privilegia fortemente latenza e reattività (`latency: 0.50`).
  - `quality`: privilegia qualità e ragionamento (`quality: 0.26`, `reasoning: 0.22`, `task_fit: 0.28`).
  - `manual`: precedenza assoluta al modello scelto dall'utente; se manca e `allow_manual_fallback` è `false`, restituisce un errore esplicito (`manual_model_unavailable`, HTTP 404).
- `service.py`: `ModelRouterService` orchestra discovery, hardware, selezione, persistenza JSON (`<data_dir>/settings/router.json`) e buffer circolare in memoria dei log decisionali (max 100 voci).
- `schemas.py` e `backend/app/api/v1/router_api.py`: API REST sotto `/api/v1/router/*`:
  - `GET /api/v1/router/status`
  - `GET /api/v1/router/config`
  - `POST /api/v1/router/config`
  - `GET /api/v1/router/models`
  - `POST /api/v1/router/refresh`
  - `POST /api/v1/router/preview`
  - `GET /api/v1/router/logs?limit=1..100`
  - `DELETE /api/v1/router/logs`

## Integrazione Chat, Memoria V4 e Voce V3

- **Memoria Personale V4**: `ChatService` chiama `retrieve_context(...)` una sola volta, passa `history_chars`, `memory_items_count` e `is_memory_recall_query` al router, e invoca `record_turn(...)` una sola volta con il modello effettivamente utilizzato (anche dopo eventuale fallback).
- **Fallback sicuro**: prima dell'emissione di qualsiasi token/chunk, errori `ModelNotFoundError`, `ProviderResponseError` o `ProviderTimeoutError` attivano il modello successivo nella catena `fallback_models` (salvo modalità `manual` con fallback disattivato). Non avviene mai retry dopo l'inizio dell'output visibile o su cancellazione.
- **Voce V3**: il frontend invia `input_mode: "voice"` durante il flusso Push-to-Talk; in modalità `AUTO` con `voice_prefer_speed` attivo il router favorisce modelli più rapidi per i task semplici/medi.
- **Header di streaming**: `POST /api/v1/chat/stream` espone `X-Jarvis-Router-Mode`, `X-Jarvis-Router-Task`, `X-Jarvis-Router-Task-Label`, `X-Jarvis-Router-Reason`, `X-Jarvis-Router-Fallback` e `X-Jarvis-Router-Time-Ms` (codificati URL-safe per piena compatibilità HTTP/1.1).

## Privacy e sicurezza

- 100% locale e funzionante offline.
- Nessun download automatico di modelli.
- I log del router e quelli applicativi non registrano mai testo dei prompt, memorie, risposte, password o token.
- Quando `JARVIS_DATA_DIR` è impostata (`%LOCALAPPDATA%\JARVIS` su Windows), la configurazione è salvata in `%LOCALAPPDATA%\JARVIS\settings\router.json` e preservata dagli aggiornamenti Tauri.

## Interfaccia frontend

- `src/lib/jarvis/router-api.ts`: client tipizzato per `/api/v1/router/*`.
- `src/components/jarvis/router-settings-panel.tsx`: pannello nelle Impostazioni per modalità, bilanciamento velocità/qualità, stickiness VRAM, priorità voce, modello manuale, risorse hardware rilevate, elenco modelli Ollama, ultima decisione e log tecnici recenti.
- `src/components/jarvis/chat.tsx`: etichetta discreta del modello/modalità nell'intestazione del messaggio assistente con tooltip di spiegazione e segnalazione visiva in caso di fallback.

## Matrice di test

- `backend/tests/test_router_v3.py`: test completi con `pytest`/`httpx`/`TestClient` (richiede dipendenze Python del backend).
- `src/test/router-api.test.ts`: test Vitest su parsing header, `input_mode`, validazione endpoint e client API.
- Verifica su Windows 11 con hardware reale (RTX 4090, Ollama attivo, Voice V3 microfono/altoparlanti) da eseguire dopo il build dell'installer.
