# JARVIS v0.4.0 — Autonomous Intelligence (Release Notes)

> Data di preparazione: 2026-12-27  
> Baseline di partenza: `v0.3.5`  
> Target di riferimento: Windows 11 desktop (Tauri 2 + React/TypeScript + Python/FastAPI + Ollama locale)  
> Stato pubblicazione: **preparato nel workspace** (nessun push Git / tag / release GitHub eseguito in questo container privo di `.git`).

## Panoramica

**JARVIS v0.4.0 — Autonomous Intelligence** introduce il layer completo di autonomia controllata, sicurezza deterministica, orchestrazione multi-agente, automazione web/browser isolata e interazione vocale continua a tre modalità con wake word locale «Jarvis», mantenendo al 100% la filosofia **local-first**, i tre database SQLite separati (`conversations.db`, `memory.db`, `operations.db`) e tutte le funzionalità consolidate in `v0.3.5` (chat streaming, Intelligent Model Router, archivio integrale delle conversazioni, memoria personale automatica, Push-to-Talk/Faster-Whisper/Silero/Piper, Tauri Updater).

## Novità principali per fase (F1–F7)

### F1 — Hardening & Foundation
- **Autenticazione locale CSPRNG 256-bit**: Tauri genera un token casuale per ogni sessione e lo passa al backend tramite variabile d'ambiente; verifica `hmac.compare_digest` fail-closed su tutti gli endpoint protetti. Nessun token in URL, log o database; lato frontend il token risiede esclusivamente in memoria JS (`src/lib/jarvis/session.ts`).
- **EventBus + SSE autenticato**: streaming eventi in tempo reale con supporto `Last-Event-ID`.
- **Database operativo `operations.db` v1**: tabelle separate da `conversations.db` e `memory.db`, con crash recovery automatico all'avvio.
- **Tauri watchdog e rotazione log**: probe `/health` autenticato, backoff con circuit breaker e rotazione `backend.1..10.log`.
- **Redazione segreti** nei log e lettura risorse hardware reali tramite `psutil` senza valori simulati.

### F2 — Permission Manager, Path Guard, Audit Log, GPU Leases & Settings v2
- **Permission Manager deterministico (backend)**: registro canonico delle operazioni con livelli di rischio. Le operazioni `HIGH` sono fail-closed: non ammettono `allow_always`, né approvazione vocale, né escalation autonoma da parte del modello/agente.
- **Taint propagation**: i dati provenienti da sorgenti non fidate (es. web) applicano taint escalation sui permessi (+1 livello di rischio) impedendo prompt-injection escalation.
- **PathGuard**: protezione anti-traversal, anti-symlink/reparse point, anti-ADS, denylist esplicita su percorsi OS/credenziali/`database`/`logs`, allowlist deny-by-default e verifica identità TOCTOU.
- **Audit Log append-only**: trigger SQLite anti-modifica/cancellazione con redazione automatica dei segreti.
- **GpuLeaseCoordinator**: coordinamento prioritario di VRAM/GPU tra voce, chat, agenti e task in background con TTL e sincronizzazione VRAM verso Ollama.
- **Settings v2**: consolidamento centralizzato delle impostazioni con backup automatico e migrazione non distruttiva.

### F3 — Tool Ecosystem, Windows Automation & Global Kill Switch
- **Migrazione non distruttiva `operations.db` v3** (con backup) per `tool_invocations`, `tasks`, `task_steps`, `proactive_events`.
- **Global Kill Switch (`< 2s`)**: arresto rapido centralizzato di agenti, tool, browser, processi figli (terminazione ad albero cross-platform) e sessione vocale, con stato e reset esplicito dalla barra superiore e dal pannello di autonomia.
- **ToolExecutionEngine + adattatori reali**:
  - `fs_tools.py` (`fs.search`, `fs.mkdir`, `fs.copy`, `fs.move`, `fs.rename` oltre a lettura/scrittura/eliminazione protette da `PathGuard` e `PermissionManager`; `approval_id` accettato solo come argomento esplicito della chiamata motore, mai dagli argomenti del tool non fidati).
  - `system_tools.py` (`os.close_app` e diagnostica di sistema).
  - `powershell_tool.py` (esecuzione non amministrativa, nessun bypass UAC, blocco cmdlet pericolosi e blocco `-Verb RunAs` corretto su boundary regex).
  - `ui_automation_tool.py` (guardia cross-platform onesta: segnala indisponibilità fuori da Windows/dipendenze mancanti).
  - `dev_tools.py` (`dev.git_status`, `dev.git_diff` read-only senza `shell=True`).
  - `memory_tools.py` (integrazione con archivio e memoria personale).
- **API autenticate `/api/v1/tools/*`**: catalogo tool, invocazione controllata, cronologia invocazioni, stato/attivazione/reset Kill Switch.

### F4 — Isolated Browser Automation & Web Intelligence
- **Internet disabilitato per default** e nessuna dipendenza cloud obbligatoria.
- **Policy anti-SSRF rigorosa (`backend/app/web/policy.py`)**: validazione DNS, HTTPS diretto, blocco loopback/reti private/link-local/metadata, controllo su ogni redirect hop e limiti di download.
- **Direct HTTPS fetch (`fetch_client.py`)**: estrazione testo da HTML, citazioni, cache TTL e marcatura obbligatoria `tainted=True, taint_sources=["web"]`.
- **Provider ricerca (`search_provider.py`)**: SearXNG configurabile come primario + fallback HTTPS diretto tramite DuckDuckGo quando Internet è abilitato dall'utente (nessuna API key né Docker obbligatori).
- **Browser isolato (`browser_adapter.py`)**: usa Edge o Chrome già installato con profilo dedicato `<data_dir>/browser_profile` senza riutilizzare sessioni personali dell'utente, integrato al Kill Switch e con stato reale della disponibilità Playwright.
- **API autenticate `/api/v1/web/*`** (incluso `PUT /api/v1/web/internet` per attivare/disattivare l'accesso controllato).

### F5 — Autonomous Multi-Agent System & Persistent Task Engine
- **7 agenti specialisti reali (`backend/app/agents/specialists.py`)**: `personal_assistant`, `research`, `coding`, `system`, `planning`, `memory`, `verification`, ciascuno con `allowed_tools` e `max_risk_ceiling` imposti deterministicamente dal backend.
- **TaskOrchestrator (`orchestrator.py`)**: esecuzione DAG (`depends_on`) persistente in `operations.db`, propagazione taint, retry solo per step idempotenti, pausa/ripresa `waiting_approval` su richieste `HIGH` e aggancio al Kill Switch.
- **API autenticate `/api/v1/agents/*` e `/api/v1/tasks/*`**.

### F6 — Voce Continua (3 Modalità + Wake Word locale «Jarvis») & Proattività
- **Tutte e tre le modalità vocali selezionabili in qualsiasi momento**:
  1. `push_to_talk` — attivazione manuale su pressione.
  2. `wake_word` — ascolto locale della wake word **«Jarvis»** su CPU tramite `openWakeWord` (con download 1-click di `hey_jarvis` e stato di disponibilità reale se non installato).
  3. `continuous` — conversazione continua con gestione turni tramite `follow_up_window_s` senza dover ripetere la wake word dopo l'attivazione, supporto barge-in e ritorno pulito in standby.
- **Push-to-Talk sempre disponibile** indipendentemente dalla modalità selezionata.
- **Rispetto rigoroso di privacy, controllo microfono e Kill Switch**: l'ascolto continuo è sempre disattivabile e viene interrotto immediatamente quando microfono, privacy o Kill Switch lo impongono.
- **Notifiche proattive locali (`backend/app/proactive/`)**: persistite in `operations.db`, disattivabili dall'utente e visibili nel Centro notifiche.
- **API voce estese**: `/voice/wakeword/status`, `/voice/wakeword/detect`, `/voice/session/state`, `/voice/mode`, `/voice/session/turn`.

### F7 — Integrazione UI, Sicurezza, Test & Release Prep `v0.4.0`
- **Pannelli integrati**:
  - `src/components/jarvis/agents.tsx` (7 specialisti reali da `/api/v1/agents`).
  - `src/components/jarvis/tasks.tsx` (CRUD task persistenti, avvio/pausa/annulla, viewer step DAG).
  - `src/components/jarvis/autonomy-panel.tsx` (catalogo tool con test rapidi `system.read`/`system.process_list`, gestione cartelle PC `Path Guard`, switch Internet controllato, URL SearXNG, ricerca web dal vivo, stato Browser isolato, storico invocazioni e Kill Switch).
  - `src/components/jarvis/shell.tsx` (pulsante rapido Kill Switch / Ripristina e Centro notifiche con eventi proattivi reali).
  - `src/components/jarvis/voice-settings-panel.tsx` (selettore a 3 modalità + stato Wake Word locale CPU e percorso `models_dir`).
  - `src/components/jarvis/dashboard.tsx` (conteggio reale dei 7 agenti e stato Internet disabilitato di default).
  - `src/components/jarvis/system.tsx` (integrazione di `AutonomyPanel`).
- **ChatActionBridge (`backend/app/services/chat_actions.py`)**: collega chat (testo/voce, streaming e non-streaming) ai tool PC reali e alla ricerca web nel rispetto di `PermissionManager`, `PathGuard` e `KillSwitchController`.
- **Smoke test CI autenticato**: corretto `.github/workflows/windows-release.yml` con token CSPRNG 256-bit, controllo `X-Jarvis-Instance-Id` e verifica fail-closed `401`.
- **Bump di versione coerente** da `0.3.5` a `0.4.0` in: `package.json`, `backend/app/__init__.py`, `backend/pyproject.toml`, `src-tauri/tauri.conf.json`, `src-tauri/Cargo.toml`, `src/lib/jarvis/store.tsx`, `src/components/jarvis/shell.tsx` e workflow `.github/workflows/windows-release.yml`.

## Stato di verifica onesto

### Verificato in container Linux
- `python3 -m py_compile` sui moduli Python F3–F7 (inclusi `chat_actions.py`, `search_provider.py`, `web_api.py`, `permissions_api.py`, `chat.py`, `main.py`): **PASS**.
- Test runtime Python stdlib per `test_f3_tools`, `test_f4_web_browser`, `test_f5_agents_tasks`, `test_f6_voice_proactive` e `test_chat_actions_and_ddg` (con stub per gli import opzionali non presenti nel container): **PASS**.
- `npx tsc --noEmit` e `npx vitest run`: **PASS (8 file, 31/31 test)**.
- Build Vite e ESLint (`compile_applet` + `lint_applet`): **PASS (0 errori)**.

### Da verificare su Windows 11 / toolchain completa (PENDING)
- Suite completa `pytest` con `fastapi`, `pydantic`, `httpx`, `starlette`, `psutil` reali.
- `cargo check` / `cargo test` e build installer NSIS firmato via Tauri 2 + PyInstaller (`windows-release.yml`).
- Test end-to-end su Windows 11 (RTX 4090 24 GB VRAM, Ollama locale):
  - Wake Word locale «Jarvis» con `openWakeWord` reale su CPU e transizioni tra le 3 modalità vocali.
  - Browser isolato con Edge/Chrome locale e `playwright` reale.
  - Automazione UI Windows (`ui_automation_tool.py`) e terminazione processi figli (`Job Objects`/Kill Switch).
  - Verifica migrazione reale su database esistenti `v0.3.5` (`conversations.db`, `memory.db`, `operations.db`, `app_settings.json`).

## Istruzioni di sincronizzazione e release su Windows / GitHub

Poiché questo ambiente non contiene una directory `.git`, il push verso `https://github.com/jacobs133/sette-stelle-jarvis-sim` e la pubblicazione della release devono essere eseguiti dal proprio workspace locale:

1. Sincronizzare i file aggiornati nel repository locale e verificare lo stato con `git status` / `git diff`.
2. Eseguire su Windows/CI:
   - `pip install -e "backend[dev,voice]"` e `pytest backend/tests`
   - `npm test && npm run lint && npm run build:tauri`
   - `cargo test --manifest-path src-tauri/Cargo.toml`
3. Verificare la coerenza di versione (`node scripts/bump-version.mjs 0.4.0` se necessario; i file sono già impostati su `0.4.0`).
4. Eseguire commit, tag `v0.4.0` e push per attivare il workflow `.github/workflows/windows-release.yml` (installer NSIS firmato + artefact updater).
