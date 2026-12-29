# JARVIS v0.4.0 — Stato di Implementazione (F1–F7)

> Versione pubblica corrente: **`0.5.0`** (bump da **`0.4.6`** con *Capri-Inspired Advanced Intelligence & Universal Computer Autonomy* — implementazione clean-room indipendente).  
> Ultimo aggiornamento: preparazione release **`v0.5.0`**.

## Legenda stati
- **IMPLEMENTED**: codice sorgente scritto e integrato nel workspace.
- **TESTED (container)**: verificato in questo container Linux (Python 3.11 stdlib / TypeScript / Vitest / Vite build / ESLint).
- **PENDING (Windows/toolchain)**: richiede `pytest`/FastAPI, `cargo`/Rust, PyInstaller, Ollama, Windows 11/RTX 4090, `openWakeWord` o `playwright`.
- **NOT VERIFIED**: non ancora eseguito o non applicabile in questo ambiente.

---

## Riepilogo fasi

| Fase | Titolo | Stato codice | Verifica container | Verifica Windows/E2E |
|---|---|---|---|---|
| **F1** | Hardening & Foundation | IMPLEMENTED | TESTED (container) | PENDING (Windows/toolchain) |
| **F2** | Permission Manager, Path Guard, Audit Log, GPU Leases, Settings v2 | IMPLEMENTED | TESTED (container) | PENDING (Windows/toolchain) |
| **F3** | Tool Ecosystem, Windows Automation & Global Kill Switch | IMPLEMENTED | TESTED (container) | PENDING (Windows/toolchain) |
| **F4** | Isolated Browser Automation & Web Intelligence | IMPLEMENTED | TESTED (container) | PENDING (Windows/toolchain) |
| **F5** | Autonomous Multi-Agent System & Persistent Task Engine | IMPLEMENTED | TESTED (container) | PENDING (Windows/toolchain) |
| **F6** | Continuous Voice (3 modalità + Wake Word «Jarvis») & Proactivity | IMPLEMENTED | TESTED (container) | PENDING (Windows/toolchain) |
| **F7** | Integrated UI, Security Review, Full Tests, Bump `0.4.0` & Release Prep | IMPLEMENTED | TESTED (container) | PENDING (Windows/toolchain) |

---

## F1 — Hardening & Foundation (COMPLETATA)
- Backend: `auth.py` (Bearer CSPRNG 256-bit, `hmac.compare_digest`, fail-closed), `events/bus.py` (`EventBus` + `Last-Event-ID`), `api/v1/events.py` (SSE), `ops_store/{schema,repository}.py` (`operations.db` v1 + crash recovery), `api/v1/system_api.py`, `logging_config.py` (redazione segreti), `routing/hardware.py` (`psutil`), `tests/test_f1_foundation.py`.
- Tauri/Rust: `Cargo.toml` (`getrandom`), `storage.rs` (log rotation `backend.1..10.log`), `backend.rs` (spawn token CSPRNG, health probe autenticato, watchdog con backoff e circuit breaker), `lib.rs` (`get_backend_connection`).
- Frontend: `session.ts`, `events-api.ts`, `tauri-platform.ts`, auth headers in `api.ts`/`memory-api.ts`/`router-api.ts`/`voice-api.ts`, `store.tsx`, `f1-session-sse.test.ts`.
- Verifica container: **PASS** (stdlib + Vitest + compile + lint). `cargo`/`pytest`/Windows E2E: **PENDING**.

## F2 — Permission Manager, Path Guard, Audit Log, GPU Leases & Settings v2 (COMPLETATA)
- Backend: `path_guard.py` (anti-traversal, anti-symlink/reparse, anti-ADS, denylist OS/credenziali/`database`/`logs`, allowlist deny-by-default, TOCTOU identity check), `audit.py` (append-only con trigger SQLite + redazione), `permissions.py` (registro canonico, fail-closed `HIGH`, no `allow_always`/voce/agente su `HIGH`, taint escalation +1, grant limitati `LOW`/`MEDIUM`, rate limit), `leases.py` (`GpuLeaseCoordinator` + coda prioritaria + TTL + Ollama VRAM sync), `permissions_api.py`, `audit_api.py`, `resources_api.py`, `settings_store.py` v2 con backup e migrazione non distruttiva, `ops_store` v2, integrazione in `chat.py`, `voice/service.py`, `routing/service.py`, `main.py`, `tests/test_f2_security_and_leases.py`.
- Frontend: `permissions-api.ts`, `governance-panel.tsx`, `system.tsx`, `f2-permissions-api.test.ts`.
- Verifica container: **PASS**. `pytest`/`cargo`/Windows E2E: **PENDING**.

## F3 — Tool Ecosystem, Windows Automation & Global Kill Switch (COMPLETATA)
- `operations.db` migrazione v3 non distruttiva (con backup) in `ops_store/schema.py` e CRUD in `ops_store/repository.py`.
- `backend/app/tools/`: `base.py`, `lifecycle.py` (`KillSwitchController` `<2s` fanout + terminazione albero processi cross-platform), `registry.py`, `engine.py` (`ToolExecutionEngine`, `approval_id` valido solo come kwarg esplicito), `fs_tools.py`, `system_tools.py`, `powershell_tool.py` (non-admin, blocco cmdlet pericolosi e regex `(?:^|\s)-verb\s+runas\b`), `ui_automation_tool.py` (guardia cross-platform onesta), `dev_tools.py`, `memory_tools.py`.
- API `/api/v1/tools/*` (`tools_api.py`) e test `backend/tests/test_f3_tools.py`.
- Verifica container: **PASS** (`py_compile` + runner stdlib). `pytest`/Windows UI Automation/Job Objects E2E: **PENDING**.

## F4 — Isolated Browser Automation & Web Intelligence (COMPLETATA)
- `backend/app/web/`: `policy.py` (anti-SSRF/DNS/HTTPS/limiti download), `fetch_client.py` (HTTPS diretto con check redirect hop, HTML→text, citazioni, cache TTL, `tainted=True, taint_sources=["web"]`), `search_provider.py` (SearXNG opzionale con stato onesto), `browser_adapter.py` (Edge/Chrome isolato in `<data_dir>/browser_profile`, Kill Switch hook, disponibilità Playwright reale).
- Internet disabilitato per default. API `/api/v1/web/*` (`web_api.py`) e test `backend/tests/test_f4_web_browser.py`.
- Verifica container: **PASS** (`py_compile` + runner stdlib). `pytest`/Playwright/Edge-Chrome E2E: **PENDING**.

## F5 — Autonomous Multi-Agent System & Persistent Task Engine (COMPLETATA)
- `backend/app/agents/`: `base.py`, `specialists.py` (7 specialisti distinti: `personal_assistant`, `research`, `coding`, `system`, `planning`, `memory`, `verification` con `allowed_tools` e `max_risk_ceiling`), `orchestrator.py` (`TaskOrchestrator` DAG `depends_on`, propagazione taint, retry solo idempotenti, pausa/ripresa `waiting_approval`, Kill Switch hook).
- API `/api/v1/agents/*` e `/api/v1/tasks/*` (`agents_api.py`) e test `backend/tests/test_f5_agents_tasks.py`.
- Verifica container: **PASS** (`py_compile` + runner stdlib). `pytest`/Ollama E2E: **PENDING**.

## F6 — Continuous Voice (3 Modalità + Wake Word «Jarvis») & Proactivity (COMPLETATA)
- `backend/app/voice/providers/wakeword.py` (`LocalWakeWordEngine`, `openWakeWord` CPU locale con stato reale) e `turn_manager.py` (`VoiceTurnManager` con `push_to_talk`, `wake_word`, `continuous`, `follow_up_window_s` senza ripetere «Jarvis», barge-in, PTT sempre disponibile, privacy/microfono/Kill Switch rispettati).
- Estesi `voice/base.py`, `config.py`, `settings_store.py`, `api/v1/voice.py` (`/voice/wakeword/status`, `/voice/wakeword/detect`, `/voice/session/state`, `/voice/mode`, `/voice/session/turn`).
- `backend/app/proactive/` (`engine.py` notifiche proattive locali disattivabili in `operations.db`), `api/v1/proactive_api.py` e test `backend/tests/test_f6_voice_proactive.py`.
- Verifica container: **PASS** (`py_compile` + runner stdlib). `pytest`/`openWakeWord`/microfono Windows E2E: **PENDING**.

## F7 — Integrated UI, Security Review, Full Tests, Bump `0.4.0` & Release Prep (COMPLETATA)
- Cablaggio completo di `tools_api`, `web_api`, `agents_api`, `proactive_api` in `backend/app/api/v1/router.py` e `backend/app/main.py`.
- Frontend: `autonomy-api.ts`, `voice-api.ts` esteso, `contracts.ts`, `agents.tsx`, `tasks.tsx`, `dashboard.tsx`, `shell.tsx` (Kill Switch rapido + notifiche proattive reali), `autonomy-panel.tsx`, `system.tsx`, `voice-settings-panel.tsx` (3 modalità + stato Wake Word locale CPU).
- Test frontend `src/test/f3-f6-autonomy-api.test.ts` (31/31 test Vitest totali passati).
- Bump versione coerente `0.3.5 → 0.4.0` in `package.json`, `backend/app/__init__.py`, `backend/pyproject.toml`, `src-tauri/tauri.conf.json`, `src-tauri/Cargo.toml`, `src/lib/jarvis/store.tsx`, `src/components/jarvis/shell.tsx`, `.github/workflows/windows-release.yml`.
- Documentazione release creata: `docs/RELEASE_NOTES_v0.4.0.md`.

## Release `v0.4.1` (fix e completamenti post-F7)
- **Bump versione coerente `0.4.0 → 0.4.1`** in `package.json`, `backend/app/__init__.py`, `backend/pyproject.toml`, `src-tauri/tauri.conf.json`, `src-tauri/Cargo.toml`, `src/lib/jarvis/store.tsx`, `src/components/jarvis/shell.tsx`, `.github/workflows/windows-release.yml`.
- **Documentazione release**: `docs/RELEASE_NOTES_v0.4.1.md`.
- **CI Windows smoke test `401 Unauthorized`**: corretto `.github/workflows/windows-release.yml` generando token CSPRNG 256-bit per lo smoke test autenticato su `/api/v1/health`, verifica `X-Jarvis-Instance-Id` e test fail-closed `401` senza header.
- **Wake Word «Jarvis» end-to-end**: `openwakeword` aggiunto come dipendenza opzionale (`pyproject.toml` + `jarvis_backend.spec`), modello `hey_jarvis` scaricabile con 1 click dal catalogo (`installer.py`), `WakeWordListener` PCM 16 kHz (`voice-audio.ts`), loop completo a 3 modalità con finestra di follow-up (`use-voice-assistant.ts`), stato live in `chat.tsx` e `models_dir` in `voice-settings-panel.tsx`.
- **Interazione PC & Ricerca Web reali dalla chat**:
  - `backend/app/services/chat_actions.py` (`ChatActionBridge`) cablato in `ChatService.send_message()`/`stream_message()` e `main.py` (`system.read`, `system.process_list`, `os.open_app`, `fs.list`/`fs.read` via `PathGuard`, `web.fetch`, `web.search` con `tainted=web` e zero auto-esecuzione di azioni `HIGH`).
  - `DEFAULT_SYSTEM_PROMPT` aggiornato per riflettere le capacità reali e la difesa da prompt injection.
  - `backend/app/web/search_provider.py`: fallback HTTPS diretto DuckDuckGo quando SearXNG non è configurato o non è raggiungibile.
  - `PUT /api/v1/web/internet`, persistenza `security.searxng_url`, `GET/PUT /api/v1/permissions/allowed-roots`.
  - `src/components/jarvis/autonomy-panel.tsx`: switch **Accesso a Internet controllato**, campo URL SearXNG, ricerca web di prova, gestione **Cartelle PC autorizzate** (`Path Guard`) e pulsanti **Test** per `system.read` / `system.process_list`.
  - Test aggiunti in `backend/tests/test_chat_actions_and_ddg.py` (4/4 passati via stdlib) e `src/test/f3-f6-autonomy-api.test.ts` (31/31 Vitest).

## Release `v0.4.1` — Critical Fixes (Wake Word «Jarvis», PC Automation & Background Intelligence)
- **Wake Word «Jarvis» reale e diagnostica** (`backend/app/voice/providers/wakeword.py`, `backend/app/api/v1/voice.py`, `src/lib/jarvis/voice-audio.ts`, `src/lib/jarvis/voice-api.ts`, `src/hooks/use-voice-assistant.ts`, `src/components/jarvis/voice-settings-panel.tsx`):
  - Rimossi i falsi stati "pronto": verifica reale di caricamento ONNX (`model_loaded`, `backbone_present`, `model_labels`, `verify_load()`), priorità al modello personalizzato `jarvis.onnx` in `voice_models/wakeword/`, endpoint `POST /api/v1/voice/wakeword/verify`.
  - Ricampionamento continuo phase-preserving verso 16 kHz (`WakeWordListener`), soglia di silenzio ridotta (`0.0003`) per non tagliare le consonanti di «Jarvis», errori espliciti per `kill_switch_active` e `privacy_or_mic_disabled`.
  - Pannello **Diagnostica reale Wake Word «Jarvis»** in Impostazioni con pulsante **Verifica modello ONNX**, slider soglia `0.15–0.90`, microfono selezionato, sample rate, frame inviati, punteggio ultimo/picco, ultimo rilevamento ed errori.
  - Nota onesta: il modello predefinito `openWakeWord` (`hey_jarvis`) è addestrato in inglese ("Hey Jarvis"); per pronuncia italiana affidabile è consigliato `jarvis.onnx` custom o regolazione della soglia.
- **Windows 11 PC Automation reale** (`backend/app/tools/app_launcher.py`, `backend/app/tools/system_tools.py`, `backend/app/security/permissions.py`, `backend/app/services/chat_actions.py`):
  - Sostituita la lista statica da 5 app con `WindowsAppLauncher` dinamico: built-in e URI ufficiali (`ms-settings:`, `explorer.exe`, `calc.exe`, `notepad.exe`, `mspaint.exe`, `wt.exe`), Registry `App Paths`, Start Menu `.lnk`, Registry `Uninstall`, `PATH`, app UWP/Store via `Get-StartApps` non-admin (`shell:AppsFolder\<AppID>`).
  - Nessun `shell=True`, nessuna elevazione/bypass UAC, verifica post-avvio (`proc.poll()` / PID in esecuzione) e rilevazione `already_running`.
  - Nuovi tool read-only `LOW`: `os.list_apps`, `os.list_windows`; fallback `tasklist`/`taskkill` su `os.close_app` (che resta sempre `HIGH` con approvazione GUI obbligatoria).
  - `ChatActionBridge` esteso per comandi naturali italiani (`apri Chrome`, `apri Discord`, `avvia Steam`, `apri Esplora file`, `apri le impostazioni di Windows`, `apri il progetto JARVIS`, `quali applicazioni sono aperte`, `quali app sono installate`, `crea una cartella sul desktop chiamata X`, `cerca il file X`, `chiudi Discord` con richiesta GUI `HIGH`).
- **Background Intelligence & Centro attività globale** (`src/lib/jarvis/activity.ts`, `src/lib/jarvis/store.tsx`, `src/components/jarvis/chat.tsx`, `src/components/jarvis/shell.tsx`):
  - Rimossi `controller.current?.abort()` e l'istanza locale di `useVoiceAssistant()` da `ChatPage`.
  - Unica istanza globale di `useVoiceAssistant()` + streaming chat in background + connessione SSE globale (desktop Tauri e HTTP locale) spostate in `JarvisProvider`: cambiare pagina non interrompe mai risposte AI, Wake Word, voce, task o agenti.
  - Barra superiore con indicatore live **«Jarvis» attivo** e nuovo **Centro attività globale** (conversazioni in streaming, task persistenti con % avanzamento reale e **Annulla**, agenti attivi, approvazioni `HIGH` in attesa, notifiche proattive e completati/errori recenti).
- **Test aggiunti**: `backend/tests/test_critical_fixes.py`, `src/test/critical-fixes.test.ts`.
- **Verifiche reali su Windows 11 ancora PENDING** (non eseguibili in questo container Linux):
  - Pronuncia reale «Jarvis» con microfono Windows 11 e modello `openWakeWord` ONNX caricato.
  - Apertura reale app Win32/UWP (Chrome, Discord, Steam, Impostazioni di Windows) e lettura `os.list_windows` tramite PowerShell non-admin.
  - Navigazione tra pagine Windows desktop durante streaming Ollama, risposta vocale TTS e task multi-agente reali.

## Release `v0.4.3` — Advanced Agent Intelligence & Full Computer Autonomy
- **Versione coerente `0.4.3`**: aggiornati `package.json`, `src-tauri/tauri.conf.json`, `src-tauri/Cargo.toml`, `backend/pyproject.toml`, `backend/app/__init__.py`, `src/components/jarvis/shell.tsx`, `src/lib/jarvis/store.tsx`, `.github/workflows/windows-release.yml`. Preservari intatti `vite.config.ts` e le dipendenze dev aggiunte dall'utente in `package.json`.
- **Documentazione release**: `docs/RELEASE_NOTES_v0.4.3.md`.
- **7 specialisti & Intelligent Orchestrator**: `backend/app/agents/{base,specialists,intelligent_orchestrator,orchestrator}.py` con prompt operativi, obiettivi, regole di collaborazione, allowlist/risk ceiling backend, selezione automatica del team minimo, esecuzione parallela read-only controllata, handoff `agent_messages`, verifica evidenze con ciclo di correzione limitato e integrazione dinamica con `ModelRouterService.route_request()`.
- **Database operativo v4**: `backend/app/ops_store/{schema,repository}.py` con migrazione non distruttiva e backup automatico `pre_ops_v4`, tabella `agent_messages`, colonne `model_used`, `reasoning_note`, `verification_status`, `correction_cycle` su `task_steps`.
- **Windows Computer Autonomy**: `backend/app/tools/computer_autonomy.py`, `ui_automation_tool.py` esteso (`restore`/`minimize`/`maximize`/`list_ui_elements`/`click_element`), `app_launcher.py` (`focus_or_launch` + impostazioni audio/schermo/rete/taskmgr), permessi canonici aggiornati in `permissions.py`, nuovi trigger italiani in `chat_actions.py`, cablaggio completo in `main.py` e `agents_api.py`.
- **Control Center UI**: nuovo **Agent Center** (`src/components/jarvis/agents.tsx`), **Attività** potenziata (`src/components/jarvis/tasks.tsx` con `%`, `model_used`, `verification_status`, dipendenze, scambi tra agenti e **Riprendi**), nuovo pannello **Computer Activity** (`src/components/jarvis/computer-activity-panel.tsx`) integrato in `src/components/jarvis/system.tsx`.

### Matrice di verifica onesta (`v0.4.3`)
| Categoria | Dettaglio |
|---|---|
| **Implementato** | Tutti i moduli backend, DB `operations.db` v4, tool `computer_autonomy`, API `/agents/*` e `/computer/status`, UI Agent Center / Attività / Computer Activity, bump `0.4.3`, `docs/RELEASE_NOTES_v0.4.3.md`. |
| **Testato automaticamente** | `py_compile` su tutti i file Python toccati; `test_v043_orchestration_autonomy.py`, `test_critical_fixes.py`, `test_chat_actions_and_ddg.py`; `tsc --noEmit`; `vitest run` (incluso `v043-agent-center.test.ts`); `compile_applet` e `lint_applet`. |
| **Testato in Linux** | Logica orchestratore, selezione team minimo, parallelizzazione step read-only, `agent_messages`, migrazione `operations.db` v4, `PathGuard`, `FindDuplicatesTool`, `FileOrganizeTool` dry-run, validazione HTTPS, sicurezza Discord solo bozza e stato `unavailable` onesto dei tool Windows. |
| **Testato su Windows 11** | **NO** — questo container è Linux. |
| **Verificato E2E** | **NO** — nessun microfono fisico, desktop Windows 11, Ollama reale o browser Playwright in questo ambiente. |
| **Non verificato (PENDING)** | Wake Word «Jarvis» su microfono Windows 11, `os.ui_automation` (`UIAutomationClient`), `os.input_control` (`SendInput`), `os.clipboard`, `os.media_control`, ricerca Spotify URI, apertura URL Chrome/Edge, OCR locale, build nativa Tauri/Rust (`cargo`) e packaging PyInstaller. |

## Release `v0.4.4` — Universal Conversational Computer Control, Direct Execution & Wake Word ONNX Fix
- **Versione coerente `0.4.4`**: aggiornati `package.json`, `src-tauri/tauri.conf.json`, `src-tauri/Cargo.toml`, `backend/pyproject.toml`, `backend/app/__init__.py`, `src/components/jarvis/shell.tsx`, `src/components/jarvis/agents.tsx`, `src/components/jarvis/tasks.tsx`, `src/lib/jarvis/store.tsx`, `.github/workflows/windows-release.yml`. Preservati intatti `vite.config.ts`, `bun.lock` e le dipendenze dev di `package.json`.
- **Documentazione release**: `docs/RELEASE_NOTES_v0.4.4.md`.
- **Fix Wake Word «Jarvis» (`melspectrogram.onnx` / `embedding_model.onnx`)**: inoltro corretto via `**kwargs` in `wakeword.py`, verifica reale presenza backbone e download/riparazione con fallback HTTPS in `installer.py`, stato `installed=false` in caso di verifica fallita.
- **Esecuzione diretta e sicura da chat/voce**: `DIRECT_USER_CHAT_ALLOWLIST` in `permissions.py` per richieste umane esplicite e non contaminate (`actor="user_chat_direct"`) su 8 tool `LOW/MEDIUM` con audit `allowed_direct_user_chat`. Operazioni `HIGH`, agenti autonomi, contesti `tainted` e policy `deny` restano invariabilmente bloccati/protetti da conferma GUI monouso.
- **Universal Computer Control & Dynamic Action Discovery**: `backend/app/services/universal_computer.py`, estensioni `ChatActionBridge`, `WindowsAppLauncher` (`%APPDATA%`/`%LOCALAPPDATA%`/`Program Files`/`WindowsApps`, protocolli URI sicuri, refresh cache su miss, fallback multi-strategia e `focus_or_launch`), `MediaControlTool` (`set_volume` 0–100%), `AppActionTool` (`explorer/open_folder`, `chrome`/`edge` `search`), `ScreenUnderstandingTool` (fallback `Windows.Media.Ocr`), prompt di sistema aggiornato in `chat.py` e cablaggio `tool_registry`/`model_provider` in `main.py`.

### Matrice di verifica onesta (`v0.4.4`)
| Categoria | Dettaglio |
|---|---|
| **Implementato** | Fix Wake Word backbone ONNX, Universal Conversational Computer Control & Direct Execution, bump coerente `0.4.4`, `docs/RELEASE_NOTES_v0.4.4.md`, workflow CI Windows aggiornato. |
| **Testato automaticamente** | `py_compile`; `test_universal_computer_control.py` (8/8), `test_critical_fixes.py` (6/6), `test_v043_orchestration_autonomy.py` (10/10), `test_chat_actions_and_ddg.py` (4/4), `test_f2_security_and_leases.py` (5/5); `tsc --noEmit`; `vitest run` (10 file, 36 test); `compile_applet` e `lint_applet` (0 errori, 11 warning preesistenti). |
| **Testato su Windows 11** | **NO** — ambiente Linux senza Win32 API, registro Windows, Core Audio, microfono fisico, Ollama reale o `openWakeWord`. |
| **Verificato E2E** | **NO** — build nativa Tauri/Rust (`cargo`), packaging PyInstaller e test live su Windows 11 vanno eseguiti tramite GitHub Actions (`windows-release.yml`) e/o su PC Windows 11. |

## Release `v0.4.5` — Universal Reasoning, Adaptive Computer Autonomy, Persistent Intelligence & Voice Sync Fix
- **Versione coerente `0.4.5`**: aggiornati `package.json`, `src-tauri/tauri.conf.json`, `src-tauri/Cargo.toml`, `backend/pyproject.toml`, `backend/app/__init__.py`, `src/components/jarvis/shell.tsx`, `src/components/jarvis/agents.tsx`, `src/components/jarvis/tasks.tsx`, `src/lib/jarvis/store.tsx`, `.github/workflows/windows-release.yml`. Preservati intatti `vite.config.ts`, `bun.lock`, devDependencies `@lovable.dev/*`, migrazione DB v4 e release notes storiche.
- **Documentazione release**: `docs/RELEASE_NOTES_v0.4.5.md`.
- **Fix sincronizzazione live Wake Word (`privacy_or_mic_disabled`)**: `POST /voice/config`, `POST /voice/mode` e `_apply_live_settings` sincronizzano subito `VoiceTurnManager` (`voice_enabled`, `wake_word_enabled`, `microphone`); `POST /voice/wakeword/detect` espone `blocked_by` e `detail`; aggiunti switch **Consenti microfono locale** e riga flag live backend in `voice-settings-panel.tsx`.
- **Universal Reasoning & Adaptive Execution**: `UniversalComputerPlanner` (`ReasoningContext`, `ExecutionOutcome`, `should_consult_planner()`, `plan_goal()`, `_validate_actions()`, `replan_after_failure()`), `ChatActionBridge` (`outcomes`, `overall_status`, `_normalize_history()`, `_is_recoverable_status()`, `_try_adaptive_recovery()` con blocco rigoroso su stati non recuperabili) e `ChatService` (`history` e `memory_summary` + `DEFAULT_SYSTEM_PROMPT` aggiornato).
- **Permessi persistenti & persistenza atomica impostazioni/voce**: `DIRECT_USER_CHAT_ALLOWLIST` estesa ai read-only sicuri con `PathGuard` (`fs.list`, `fs.read`, `fs.search`, `fs.find_duplicates`, `dev.inspect`, `dev.git_status`, `dev.git_diff`); `autonomy_mode` (`conservative`/`balanced`/`autonomous`) e `persistent` grant solo `LOW`/`MEDIUM`/`user_ui` (mai `HIGH`, `shell`, `security`, `tainted`); validatori `wake_word_threshold` e `follow_up_window_s` in `settings_store.py`; `fsync` in `save_persisted_voice_config()`; fallback da `app_settings.json` se `voice.json` è assente o vuoto; preservazione microfono temporaneamente scollegato e campo `follow_up_window_s` in `voice-settings-panel.tsx`.
- **Nuovi test**: `backend/tests/test_v045_reasoning_and_persistence.py`.
- **Limiti noti**: nessun selettore UI ancora dedicato per `autonomy_mode` in `autonomy-panel.tsx`; qualità semantica con Ollama reale e test E2E su Windows 11 restano PENDING dopo push/tag `v0.4.5`.

## Release `v0.4.6` — Universal Execution Reliability, Real Multi-Provider Search, Known Folders PathGuard, Verified Spotify Control & Wake Word Reliability
- **Versione coerente `0.4.6`**: aggiornati `package.json`, `src-tauri/tauri.conf.json`, `src-tauri/Cargo.toml`, `backend/pyproject.toml`, `backend/app/__init__.py`, `src/components/jarvis/shell.tsx`, `src/components/jarvis/agents.tsx`, `src/components/jarvis/tasks.tsx`, `src/lib/jarvis/store.tsx`, `.github/workflows/windows-release.yml`. Preservati intatti `vite.config.ts`, `bun.lock`, devDependencies `@lovable.dev/*`, migrazione DB v4 e release notes storiche.
- **Documentazione release**: `docs/RELEASE_NOTES_v0.4.6.md`.
- **Execution Engine verificato**: `ExecutionOutcome` esteso con `stage`, `verified`, `evidence`, `canonical_status` (`completed`/`partially_completed`/`failed`/`awaiting_approval`/`unavailable`) e `verify_tool_result()` in `universal_computer.py`; prompt anti-allucinazione e rimozione gergo interno in `chat.py` e `chat_actions.py`.
- **Ricerca web reale multi-provider**: `search_provider.py` riscritto con catena `SearXNG -> DDG HTML -> DDG Lite -> Browser isolato Playwright -> Wikipedia API (it/en)`; mai `ok=True` su 0 risultati; `browser_adapter.py` con chiusura banner cookie e `search_web()`; `active_browser` collegato in `main.py`.
- **Windows Known Folders & PathGuard pulito**: nuovo `windows_paths.py` (`SHGetKnownFolderPath` -> Registro `User Shell Folders` -> OneDrive/env -> `Path.home()`), radici utente sicure di default in `main.py`, fix clobber `allowed_roots=[]` in `settings_api.py`, errori italiani chiari senza leak `Path Guard` in `fs_tools.py` e `computer_autonomy.py`.
- **Spotify Control verificabile**: nuovo `spotify_control.py` integrato in `AppActionTool` (Windows Media Session GSMTC + optional `SPOTIFY_ACCESS_TOKEN` Web API + `score_track_match()`); fallback URI desktop onesto (`partially_completed`/`verified=False` se non confermato).
- **Wake Word «Jarvis» potenziata**: preprocessing PCM s16le (rimozione DC offset, normalizzazione solo parlato), calibrazione rumore ambiente persistita (`POST /voice/wakeword/calibrate`), conferma multi-frame (`wake_word_confirmation_frames`), trasparenza `model_target` (`hey_jarvis` vs `jarvis_custom`), hook `set_secondary_verifier()`, `echoCancellation`/`noiseSuppression`/`autoGainControl: false`, resampling anti-aliasing 2-tap + interpolazione lineare, pre-roll 1 chunk e meter segnale live in `voice-settings-panel.tsx`.
- **Nuovi test**: `backend/tests/test_v046_reliability.py`.
- **Limiti noti**: nessun modello italiano `jarvis.onnx` custom bundled; `SPOTIFY_ACCESS_TOKEN` opzionale; selettore UI `autonomy_mode` ancora assente; test E2E su Windows 11, Ollama reale, Spotify desktop e microfono fisico restano PENDING.

## Open Items & Toolchain Limits
- Nessuna directory `.git` presente nel container: nessuna operazione di commit/push/tag/release GitHub è stata eseguita né simulata.
- `pytest`, `fastapi`, `pydantic`, `httpx`, `starlette`, `psutil`, `openwakeword`, `playwright`, `cargo`/`rustc` e PyInstaller non sono installati in questo container Linux.
- Tutti i moduli opzionali riportano lo stato di disponibilità reale senza simulare hardware, provider AI o capacità inesistenti.
