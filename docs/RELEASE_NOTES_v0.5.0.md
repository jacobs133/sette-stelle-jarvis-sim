# JARVIS v0.5.0 — Capri-Inspired Advanced Intelligence & Universal Computer Autonomy

## Nota di conformità licenza e analisi fonti
- Questa release è un'implementazione **indipendente e clean-room** all'interno dell'architettura esistente di JARVIS (Python/FastAPI + SQLite + Tauri/React/TypeScript).
- Il repository di riferimento *Capri Desktop* (`PolyForm Noncommercial 1.0.0`) **non era presente localmente** nel workspace; i dettagli architetturali pubblici verificati online sono stati usati esclusivamente come ispirazione concettuale.
- Nessun codice, asset, modello, avatar, interfaccia o mod di Capri Desktop è stato copiato o integrato. Nessuna nuova dipendenza npm o Python è stata introdotta.

## Novità principali

### 1. Percezione unificata dello schermo e input sicuro
- Nuovo modulo `backend/app/tools/computer_perception.py`:
  - `UIElement` e `PerceptionSnapshot` con hash deterministico SHA-256 (`content_hash`).
  - `diff_snapshots()` per rilevare variazioni reali di finestra, layout ed elementi UI.
  - `resolve_target()` con priorità a Windows UI Automation (`uia_invoke`) rispetto a suggerimenti OCR (`ocr_visual_hint`).
  - `StaleContextGuard` per bloccare clic/input su finestre cambiate o snapshot obsoleti e prevenire loop di clic ripetuti.
  - `capture_windows_uia_tree_sync()` (PowerShell non-admin `System.Windows.Automation`, stato onesto fuori da Windows).
- Esteso `backend/app/tools/ui_automation_tool.py` con azioni `get_bounds`, `focus_element`, `set_value` (`ValuePattern`), `perception_snapshot`, fallback `TogglePattern` e metadati `bounds`/`enabled`/`focused`.
- Rafforzato `InputControlTool` (`backend/app/tools/computer_autonomy.py`) con hook Kill Switch `input_control_release`, rilascio garantito di mouse/modificatori in `try ... finally`, controllo `stale_context`, scorciatoie `select_all`/`copy`/`paste`.
- Collegato `ComputerPerceptionEngine` in `backend/app/main.py` ed esposto `perception_available` su `/api/v1/computer/status`.

### 2. Intelligence browser multi-scheda e ricerca comparativa reale
- Nuovo modulo `backend/app/web/research_synthesizer.py`:
  - `extract_price_candidates()` con supporto EUR/USD/GBP in formati europei e US (fixato anche il matching del simbolo `€` finale senza word boundary).
  - `build_comparison_table()` per tabelle Markdown leggibili con stato verifica reale.
  - `ResearchSynthesizer.compare()` con fetch parallelo di pagine HTTPS reali, marcatura obbligatoria `tainted=True, taint_sources=['web']` e segnalazione onesta di prezzi mancanti o errori di fetch (zero cifre inventate).
- Esteso `IsolatedBrowserAdapter` (`backend/app/web/browser_adapter.py`) con gestione schede (`list_tabs`, `new_tab`, `switch_tab`, `close_tab`), estrazione strutturata (`extract_structured_data`) e monitoraggio download reali (`list_downloads`, distinguendo file completati da `.crdownload`/`.part`).
- Nuovi endpoint autenticati in `backend/app/api/v1/web_api.py` protetti da `PermissionManager` e `KillSwitchController`.

### 3. Esecuzione a ciclo chiuso e fallback Spotify onesto
- Aggiunti `NON_IDEMPOTENT_NO_BLIND_RETRY_TOOLS` e `can_safely_retry()` in `backend/app/services/universal_computer.py` per impedire retry ciechi di tool non idempotenti o con esito incerto.
- Esteso `verify_tool_result()` per distinguere esplicitamente `stale_context`.
- Rafforzato `verify_upstream_evidence()` in `backend/app/agents/intelligent_orchestrator.py` per rifiutare evidenze `stale_context` o `partially_completed`.
- Aggiunto fallback onesto `_read_spotify_window_hint_sync()` in `backend/app/tools/spotify_control.py` (con verifica nome processo `spotify` non-admin via `PROCESS_QUERY_LIMITED_INFORMATION`) usato solo quando GSMTC non ha sessioni attive: restituisce `verified=False, status='partially_completed'`, senza mai fingere riproduzione confermata.

### 4. Monitoraggi persistenti (SQLite v5) e crash recovery sicuro
- Aggiornato `operations.db` a `OPERATIONS_SCHEMA_VERSION = 5` con migrazione non distruttiva e backup online automatico (`scheduled_items`, `task_steps.stage`, `task_steps.evidence`).
- Aggiornato `mark_unclean_sessions_interrupted()`: i task interrotti durante step non idempotenti passano a `needs_review` (mai rieseguiti automaticamente); gli altri passano a `paused`.
- Estesi `ProactiveEngine` (`backend/app/proactive/engine.py`) e `backend/app/api/v1/proactive_api.py` per timer, promemoria e watcher download persistenti con loop di polling cancellabile in `backend/app/main.py` (sospeso automaticamente quando il Kill Switch è attivo).
- Aggiornata UI JARVIS (`computer-activity-panel.tsx`, `tasks.tsx`, `autonomy-api.ts`) preservando l'identità visiva esistente: conteggio schede/download browser, disponibilità percezione UIA, elenco timer/monitoraggi attivi annullabili e stato/avviso `needs_review`.

## Verifiche eseguite in container Linux
- `py_compile` su tutti i file Python nuovi/modificati: **PASS**
- `test_v050_capri_autonomy`: **14/14 PASS**
- `test_v046_reliability`, `test_v045_reasoning_and_persistence`, `test_universal_computer_control`, `test_critical_fixes`, `test_v043_orchestration_autonomy`: **49/49 PASS** (con stub stdlib in memoria per `pydantic`/`fastapi`/`starlette`/`httpx` dove non installati nel container)
- Frontend `npx tsc --noEmit`: **0 errori**
- Frontend `npx vitest run`: **10 file / 36 test PASS**

## Verifiche ancora da eseguire su Windows 11
- Ispezione UI Automation live (`get_bounds`, `focus_element`, `set_value`, `TogglePattern`) su finestre reali Windows 11.
- Rilascio reale input mouse/tastiera con Kill Switch e controllo `StaleContextGuard` multi-monitor.
- Sessioni browser reali con Playwright + Edge/Chrome isolato e download completi.
- Controllo Spotify desktop reale (GSMTC + fallback titolo finestra con verifica processo).
- Wake Word su microfono fisico e pipeline voce end-to-end.
- Build Tauri/PyInstaller/NSIS e firma updater Ed25519 tramite GitHub Actions.
