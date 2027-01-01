# JARVIS v0.6.1 — Runtime Integration & Windows Deployment

Data: 2027-01-01
Repository ufficiale: `https://github.com/jacobs133/sette-stelle-jarvis-sim`

## Obiettivo
Portare tutte le correzioni architetturali del Core Engine 0.6.0 a piena integrazione runtime, verifica automatica, coerenza versioni e prontezza per il packaging/aggiornamento Windows tramite Tauri Updater.

## Novità e correzioni principali
- **Fix reali emersi dall'esecuzione completa dei test Python**:
  - `ToolRegistry.discover_tools()`: aggiunto stemming leggero per match singolare/plurale italiano/inglese (es. `"ricordo"` ↔ `"ricordi"`), così `memory.search` viene trovato in modo affidabile.
  - `OllamaProvider.stream()`: chiusura garantita (`try ... finally: await inner.aclose()`) del generatore `stream_events()` su chiusura anticipata, evitando leak della connessione HTTP NDJSON.
  - `ChatService`: accesso sicuro `getattr(request, "images", None)` per evitare `AttributeError` con richieste duck-typed senza campo immagini.
- **Diagnostica operativa completa (`GET /api/v1/diagnostics/full`) e UI**:
  - Controllo reale di versioni pacchetti (`importlib.metadata`), dipendenze core/opzionali mancanti, timestamp ISO-8601, errori catturati, stato Ollama/modelli/native tools, Tool Registry e Task Orchestrator.
  - Parametro `?frontend_version=` con verifica esplicita di compatibilità (`version_match`).
  - Sezione interattiva **"Esegui diagnostica completa"** integrata direttamente nel pannello Diagnostica con tabella a 5 livelli su tutti i 13 sottosistemi.
- **Controllo robusto disallineamento versione**:
  - Introdotta costante centralizzata `src/lib/jarvis/version.ts` (`JARVIS_APP_VERSION`), sincronizzata automaticamente da `scripts/bump-version.mjs`.
  - Banner di allerta diagnostico persistente (`DesktopStatusBanner`) sia in modalità desktop Tauri sia in modalità HTTP locale quando la versione del backend non coincide con quella del frontend.
- **Packaging Windows e CI**:
  - `backend/packaging/jarvis_backend.spec`: aggiunti hidden imports critici (`ctypes.wintypes`, `pydantic_settings`, `pydantic_core`, `httpx`, `httpcore`, `h11`, `psutil` e moduli runtime `app.*`) e raccolta condizionale di `certifi` oltre a `mss`, `PIL`, `pytesseract`, `playwright` e motori vocali.
  - `.github/workflows/windows-release.yml`: esecuzione di `pytest backend/tests/test_v060_core_engine.py -v` prima del packaging PyInstaller, verifica automatica di `GET /api/v1/diagnostics/full` nello smoke test del binario impacchettato e aggiornamento `releaseBody` a `v0.6.1`. Chiavi di firma e configurazione Tauri Updater invariate.
- **Verifica automatica Windows 11 non invasiva**:
  - Nuovo script `scripts/verify-windows-runtime.ps1` per verificare su Windows 11 backend, coerenza versione, Ollama, Tool Registry, dipendenze, File System PathGuard, Memoria, Task Orchestrator, Kill Switch, gestione errori e stato dei probe hardware senza azioni distruttive.

## Compatibilità aggiornamento
Gli utenti con JARVIS **v0.6.0** possono aggiornarsi a **v0.6.1** tramite il normale flusso Tauri Updater (`latest.json` su GitHub Releases) una volta pubblicata la release firmata dal runner Windows di GitHub Actions.
