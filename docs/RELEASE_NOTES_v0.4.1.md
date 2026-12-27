# JARVIS v0.4.1 — Release Notes

> Data di preparazione: 2026-12-27  
> Baseline di partenza: `v0.4.0`  
> Target di riferimento: Windows 11 desktop (Tauri 2 + React/TypeScript + Python/FastAPI + Ollama locale)  
> Stato pubblicazione: **preparato nel workspace** (nessun push Git / tag / release GitHub eseguito in questo container privo di `.git`).

## Novità e correzioni principali in `v0.4.1`

### 1. Interazione reale con il PC e ricerca Web dalla chat
- **`ChatActionBridge` (`backend/app/services/chat_actions.py`)**: collegato sia a `send_message` che a `stream_message` in `ChatService` e inizializzato in `main.py`. Esegue in modo deterministico e protetto da `PermissionManager`, `PathGuard` e `KillSwitchController`:
  - `system.read` (telemetria CPU/RAM/GPU reale)
  - `system.process_list` (processi attivi)
  - `os.open_app` (app allowlistate Windows: `notepad`, `calculator`, `explorer`, `paint`, `vscode` — sottoposte a policy/approvazione)
  - `fs.list` / `fs.read` per percorsi espliciti nelle cartelle autorizzate dal `Path Guard`
  - `web.fetch` per URL `https://` espliciti e `web.search` per query di ricerca naturali in italiano (es. «cerca su internet…», «notizie su…», «meteo a…», «cerca informazioni su…»)
- **Prompt di sistema aggiornato** (`DEFAULT_SYSTEM_PROMPT`): riflette le capacità PC/Web reali e mantiene la difesa da prompt injection (`tainted=web`).
- **Fallback ricerca HTTPS diretto (`backend/app/web/search_provider.py`)**: quando SearXNG non è configurato o non è raggiungibile, utilizza DuckDuckGo HTML via HTTPS (senza API key né Docker obbligatori), con validazione anti-SSRF tramite `WebPolicy` e risultati sempre marcati `tainted=True, taint_sources=["web"]`.
- **Nuovi endpoint e persistenza**:
  - `PUT /api/v1/web/internet` (toggle **Accesso a Internet controllato** persistito in `app_settings.json` e `operations.db`)
  - Persistenza di `security.searxng_url` in `PUT /api/v1/web/search/config`
  - `GET/PUT /api/v1/permissions/allowed-roots` (gestione persistente delle cartelle locali autorizzate dal `Path Guard`)
- **Pannello `Sistema → Strumenti, Web & Kill Switch` potenziato** (`src/components/jarvis/autonomy-panel.tsx`):
  - Switch **Accesso a Internet controllato**
  - Campo URL SearXNG opzionale con pulsante salva
  - **Test ricerca web dal vivo** con risultati e link cliccabili
  - Gestione **Cartelle PC autorizzate (Path Guard)** (aggiunta/rimozione)
  - Pulsanti **Test** rapidi per i tool di sola lettura (`system.read`, `system.process_list`)

### 2. Wake Word locale «Jarvis» end-to-end
- `openwakeword` aggiunto come dipendenza opzionale (`backend/pyproject.toml`, `backend/packaging/jarvis_backend.spec`).
- Voce `hey_jarvis` scaricabile con 1 click nel catalogo modelli (`installer.py`).
- `WakeWordListener` PCM 16 kHz (`src/lib/jarvis/voice-audio.ts`), loop vocale completo a 3 modalità con finestra di follow-up (`src/lib/jarvis/use-voice-assistant.ts`), stato live in `chat.tsx` e percorso `models_dir` in `voice-settings-panel.tsx`.

### 3. Fix smoke test CI Windows (`401 Unauthorized`)
- Aggiornato `.github/workflows/windows-release.yml` per generare un token CSPRNG 256-bit nello smoke test release, inviare `Authorization: Bearer` su `/api/v1/health`, verificare `X-Jarvis-Instance-Id` e confermare il comportamento fail-closed `HTTP 401` senza autenticazione.

### 4. Sicurezza e compatibilità preservate
- Nessuna azione `HIGH` (PowerShell, delete, kill process, close app, UI automation, browser interattivo) viene mai eseguita automaticamente dalla chat.
- Internet resta **disabilitato per default** finché l'utente non attiva esplicitamente lo switch.
- I tre database (`conversations.db`, `memory.db`, `operations.db`) e le funzionalità `v0.3.5` / `v0.4.0` restano invariati.

## Versione allineata ovunque su `0.4.1`
- `package.json`
- `src-tauri/tauri.conf.json`
- `src-tauri/Cargo.toml`
- `backend/pyproject.toml`
- `backend/app/__init__.py`
- `src/components/jarvis/shell.tsx`
- `src/lib/jarvis/store.tsx`
- `.github/workflows/windows-release.yml`

## Verifica eseguita in container Linux
- `npx tsc --noEmit` & `npx vitest run` (8 file, 31/31 test): verificati dopo il bump.
- `compile_applet` (build Vite) & `lint_applet` (ESLint, 0 errori): verificati dopo il bump.
- `python3 -m py_compile` & test unitari stdlib `backend/tests/test_chat_actions_and_ddg.py` (4/4): **PASS**.

## Passaggi per pubblicare la release su GitHub / Windows
1. Sincronizzare i file nel repository locale `https://github.com/jacobs133/sette-stelle-jarvis-sim`.
2. Eseguire commit, tag `v0.4.1` e push (`git tag v0.4.1 && git push && git push origin v0.4.1`) per avviare `.github/workflows/windows-release.yml` (installer NSIS firmato e artefatti updater).
3. Verificare su Windows 11 i test dal vivo (tool PC, ricerca online reale, wake word/microfono e `pytest backend/tests`).
