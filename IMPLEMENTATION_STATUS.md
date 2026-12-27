# JARVIS v0.4.0 — Stato di Implementazione (F1–F7)

> Versione pubblica corrente: **`0.4.1`** (bump da **`0.4.0`** con interazione PC/Web reale in chat, Wake Word «Jarvis» end-to-end e fix CI smoke test `401`).  
> Ultimo aggiornamento: preparazione release **`v0.4.1`**.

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

## Open Items & Toolchain Limits
- Nessuna directory `.git` presente nel container: nessuna operazione di commit/push/tag/release GitHub è stata eseguita né simulata.
- `pytest`, `fastapi`, `pydantic`, `httpx`, `starlette`, `psutil`, `openwakeword`, `playwright`, `cargo`/`rustc` e PyInstaller non sono installati in questo container Linux.
- Tutti i moduli opzionali riportano lo stato di disponibilità reale senza simulare hardware, provider AI o capacità inesistenti.
