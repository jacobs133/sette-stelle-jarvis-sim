# JARVIS Desktop — Release Notes v0.4.3

**Titolo:** Advanced Agent Intelligence & Full Computer Autonomy  
**Data preparazione:** 2026-12-28  
**Versione precedente:** `0.4.1`

> Nota di trasparenza: questa release è preparata nel repository (`0.4.3` coerente su frontend, Tauri/Rust, backend Python e workflow CI). Nessun tag/release GitHub è stato pubblicato automaticamente da questo ambiente.

## 1. Intelligent Specialist Agent System (7 specialisti reali)
Potenziati i sette specialisti esistenti (`personal_assistant`, `research`, `coding`, `system`, `planning`, `memory`, `verification`) in `backend/app/agents/base.py` e `backend/app/agents/specialists.py`:
- `system_prompt` operativo distinto per ciascun agente.
- `objectives`, `collaboration_rules`, `output_format` e `timeout_seconds` dedicati.
- Allowlist tool e `max_risk_ceiling` applicati rigorosamente lato backend dal `TaskOrchestrator` e dal `PermissionManager`.

## 2. Intelligent Agent Orchestrator & `operations.db` v4
- Nuovo modulo `backend/app/agents/intelligent_orchestrator.py`:
  - Selezione automatica del team minimo (`direct`, `single_specialist`, `multi_specialist`, `full_plan`).
  - Verifica oggettiva delle evidenze prodotte dagli step precedenti (`verify_upstream_evidence`).
- Aggiornato `backend/app/agents/orchestrator.py`:
  - Esecuzione parallela controllata (`asyncio.gather` + semaforo) per gli step `read-only` indipendenti; serializzazione sicura per i tool mutanti.
  - Handoff strutturati, segnalazioni errore e richieste di correzione salvati in `operations.db` v4 (`agent_messages`).
  - Ciclo di auto-correzione limitato (`max_correction_cycles=2`) solo per step idempotenti.
  - Integrazione dinamica con `ModelRouterService.route_request()` (nessun caricamento simultaneo di 7 modelli in VRAM).
- Migrazione non distruttiva `operations.db` → v4 (`backend/app/ops_store/schema.py` e `repository.py`) con backup automatico `pre_ops_v4`.

## 3. Full Windows Computer Autonomy
- Nuovo `backend/app/tools/computer_autonomy.py` registrato in `main.py` e `permissions.py`:
  - `os.screen_read` (`LOW`): finestra attiva/dimensioni e OCR locale opzionale (`mss`/`PIL`/`pytesseract`), zero cloud.
  - `os.input_control` (`HIGH`): clic, doppio clic, clic destro, scroll, drag, digitazione Unicode (`SendInput`) e scorciatoie, abortabile via Kill Switch.
  - `os.clipboard` (`HIGH`): lettura/scrittura protetta con redazione automatica dei segreti (`redact_secrets()`).
  - `os.media_control` (`LOW`): play/pausa, traccia successiva/precedente, volume +/-, muto.
  - `os.app_action` (`MEDIUM`): Spotify (`open`, `search`), Chrome/Edge (`open_url` solo HTTPS pubblici), Discord (`open`, `draft_message` — **mai** invio automatico), Office (`open_document` dentro `PathGuard`).
  - `fs.find_duplicates` (`LOW`): rilevamento duplicati reale SHA-256 dentro `PathGuard`.
  - `fs.organize` (`MEDIUM`): organizzazione per categoria con `dry_run=true` predefinito, mai elimina file.
- Potenziati `WindowsAppLauncher` (`focus_or_launch`, alias `impostazioni audio/schermo/rete`, `gestione attività`) e `WindowsUiAutomationTool` (`restore_window`, `minimize_window`, `maximize_window`, `list_ui_elements`, `click_element` via `UIAutomationClient` non-admin).
- Esteso `ChatActionBridge` con comandi naturali italiani per media/Spotify, schermo, duplicati e anteprima organizzazione file.

## 4. Agent Center & Computer Activity UI
- Nuove API: `POST /api/v1/agents/preview-strategy`, `POST /api/v1/agents/orchestrate`, `GET /api/v1/agents/history`, `GET /api/v1/agents/messages`, `GET /api/v1/computer/status`.
- Ridisegnato **Agent Center** (`src/components/jarvis/agents.tsx`) con KPI live, input di orchestrazione autonoma con anteprima team, tab Specialisti / Collaborazione / Cronologia e schede dettagliate.
- Aggiornata pagina **Attività** (`src/components/jarvis/tasks.tsx`) con `%` avanzamento, `model_used`, `verification_status`, dipendenze, scambi tra agenti e pulsante **Riprendi**.
- Nuovo pannello **Computer Activity** (`src/components/jarvis/computer-activity-panel.tsx`) integrato in `Sistema`.

## 5. Sicurezza preservata
- Nessun `shell=True`, nessun bypass UAC, nessun upload cloud di screenshot/appunti.
- Conferma **esclusivamente GUI** per tutte le operazioni `HIGH` (`os.input_control`, `os.clipboard`, `os.ui_automation`, `os.close_app`, `system.process_kill`, `os.powershell`, `fs.delete`).
- Propagazione `tainted=web` e `KillSwitchController` sempre prioritari.
- Internet disattivato per default; tre database SQLite separati invariati.

## 6. Limiti noti / verifiche ancora PENDING su Windows 11
- Wake Word «Jarvis» con microfono fisico Windows 11 e ONNX `openWakeWord`.
- Esecuzione reale su Windows 11 di `os.ui_automation`, `os.input_control`, `os.clipboard`, `os.media_control`, Spotify URI, apertura URL Chrome/Edge e OCR locale.
- Build nativa Tauri/Rust (`cargo`) e packaging PyInstaller.
