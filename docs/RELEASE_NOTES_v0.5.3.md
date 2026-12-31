# JARVIS v0.5.3 — Architectural Repair & Autonomous Computer Intelligence

Note di rilascio per la versione **0.5.3**. Questa versione corregge in modo strutturale le cause radice emerse dall'audit forense di `0.5.2`, mantenendo invariata l'architettura esistente (Python/FastAPI, React/TypeScript, Tauri 2, Ollama, SQLite, GitHub Actions/Updater).

## Novità principali

### 1. Tracciamento strutturato e pannello Diagnostica
- Nuovo modulo `backend/app/observability/tracing.py` con `TraceStore`, `ExecutionTrace`, `TraceEvent`, propagation tramite `ContextVar` e 13 eventi canonici.
- Redazione automatica di segreti (`password`, `token`, `cookie`, header `Bearer`, payload immagine base64) e sink JSONL opzionale con rotazione a 5 MB.
- Nuovi endpoint in `backend/app/api/v1/diagnostics_api.py`:
  - `GET /api/v1/diagnostics/traces`
  - `GET /api/v1/diagnostics/traces/{request_id}`
  - `DELETE /api/v1/diagnostics/traces`
  - `GET /api/v1/diagnostics/health-summary`
- Header `X-Request-Id` restituito su `/chat` e `/chat/stream`.
- Nuovo pannello frontend **Diagnostica** (`src/components/jarvis/diagnostics-panel.tsx`) montato in **Sistema**, con filtri errori, timeline espandibile e controlli CDP opt-in.

### 2. Visione multimodale locale end-to-end
- Estesi `ProviderMessage`, `GenerationRequest`, `GenerationResult` e `OllamaProvider` per immagini base64, `tools`/`tool_calls`, `response_format`, `think` e `POST /api/show`.
- Nuovo `backend/app/tools/screen_capture.py` con cattura multi-monitor e coordinate negative (`mss` con fallback Windows `CopyFromScreen`), `FrameLifecycleManager` con TTL e release esplicito, `compute_visual_change` e `OllamaVisionService`.
- `ScreenUnderstandingTool` aggiornato per mantenere il frame vivo tra OCR e visione locale e rilasciarlo subito dopo il consumo.
- `set_vision_localizer()` collegato nel lifecycle di `backend/app/main.py`.
- Rilevamento semantico IT/EN ampliato per domande naturali sullo schermo (*"Cosa sto guardando?"*, *"Descrivimi questa finestra"*, *"Che errore è comparso?"*, *"Dove devo cliccare?"*, ecc.).

### 3. Native Ollama Tool Calling + fallback JSON validato
- `build_ollama_tool_schemas()` e `run_native_or_json_tool_step()` in `backend/app/services/universal_computer.py`: preferiscono `tools`/`tool_calls` nativi di Ollama e ripiegano su JSON validato (`format="json"`) senza mai consentire auto-autorizzazione del modello.

### 4. Model Router vision-aware e VRAM-aware
- `TaskClassification.requires_vision` e `detect_vision_intent()` nel classificatore.
- `discovery.py` verifica le capacità reali via `POST /api/show` con cache `name@digest`.
- `selector.py` privilegia modelli multimodali quando `requires_vision=True` mantenendo il modello principale (riferimento Qwen 3.5 27B su RTX 4090 24 GB) per il ragionamento generale.
- Nessun download automatico di modelli.

### 5. Browser Intelligence: CDP loopback opt-in e sync policy
- `BrowserAdapter` supporta `connect_cdp()` / `disconnect_cdp()` con validazione stretta solo loopback (`127.0.0.1`, `localhost`, `::1`, porta `1024–65535`, nessuna credenziale nell'URL) e richiede `user_opt_in: true` dall'API.
- Disconnessione sicura: lascia aperto il browser dell'utente.
- Fallback Playwright isolato e stato onesto `partially_completed` su avvio esterno senza verifica DOM.
- Sincronizzazione policy internet unificata (`sync_internet_policies`) tra `settings_api.py` e `web_api.py`.

### 6. Unificazione ChatActionBridge ↔ TaskOrchestrator e guardia di onestà
- `ChatActionBridge.attach_orchestrator()` collegato in `main.py` per sincronizzare i task eseguiti dalla chat con lo stato canonico dell'orchestratore.
- Corretto l'uso di `actor="chat"` verso `user_chat_direct` sulle operazioni locali dirette, mantenendo `HIGH` sempre bloccato dietro approvazione GUI monouso.
- Step 5c: se un avvio esterno di Chrome/Edge non espone verifica DOM, esegue follow-up verificato con `web.search` quando internet è abilitato e permesso.
- Guardia di onestà `_COMPLETION_CLAIM_RE` rafforzata contro falsi completamenti (*"Ho cercato..."*, *"Sto cercando..."*, *"Ho controllato..."*, *"Ho verificato..."*).

## Invarianti di sicurezza preservati
- `PermissionManager` deterministico lato backend (`HIGH` = sola approvazione GUI monouso).
- Nessuna auto-approvazione da parte dei modelli.
- PowerShell non-admin, `PathGuard`, taint tracking su contenuti web, Discord solo bozza.
- Kill Switch globale con arresto immediato e rilascio input.
- Nessun download automatico di modelli; chiavi di firma e configurazione updater invariate.

## Matrice di verifica e punti pendenti Windows 11
- I test unitari pure-Python (`backend/tests/test_v053_architecture.py`), la compilazione Python (`py_compile`), e build/lint frontend sono eseguibili in ambiente Linux CI/sandbox.
- Restano esplicitamente **`PENDING`** fino al collaudo reale su Windows 11 + RTX 4090 + Ollama + Playwright:
  - Cattura schermo reale multi-monitor/DPI negativi (`mss` / `CopyFromScreen`).
  - Probe `POST /api/show` e inference multimodale/tool-calling su modelli Ollama reali (es. Qwen 3.5 27B + modello vision locale).
  - Connessione CDP opt-in a Chrome/Edge reale avviato con `--remote-debugging-port`.
  - Test end-to-end FastAPI/httpx/Playwright completi.
  - Build NSIS firmata e pubblicazione GitHub Release tramite GitHub Actions.
