# JARVIS Desktop per Windows (Tauri 2)

Guida tecnica e operativa alla distribuzione desktop Windows di JARVIS, costruita attorno a **Tauri 2**, **React 19 / Vite (SPA)**, **FastAPI (PyInstaller `--onedir`)** e **Ollama locale**.

## Architettura

- **Frontend unico:** lo stesso codice React/Vite della versione web viene compilato in modalità statica SPA tramite `vite.tauri.config.ts` (`npm run build:tauri`). Le configurazioni SSR (`vite.config.ts`, `vite.standalone.config.ts`) restano invariate.
- **Host nativo Tauri 2 (`src-tauri/`):**
  - Finestra singola con `tauri-plugin-single-instance` (un doppio clic aggiuntivo porta in primo piano la finestra esistente).
  - Permessi minimi in `src-tauri/capabilities/default.json`.
  - Avvio silenzioso (`CREATE_NO_WINDOW`) del backend Python locale senza aprire PowerShell né terminali.
  - Scelta automatica della porta su `127.0.0.1` (preferita `8000`, fallback porta libera effimera se occupata; si aggancia automaticamente se un backend JARVIS è già attivo sulla `8000`).
  - **Windows Job Object** con `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`: alla chiusura o in caso di crash di JARVIS, Windows termina automaticamente anche il processo Python figlio liberando la porta.
  - Verifica non bloccante di **Ollama** (`http://127.0.0.1:11434/api/tags`): se Ollama non è installato o non è avviato, JARVIS si apre comunque mostrando un avviso chiaro e **non scarica automaticamente alcun modello AI**.
- **Backend FastAPI impacchettato (`backend/packaging/`):**
  - Distribuito come cartella PyInstaller `--onedir` (`backend/jarvis-backend.exe` + librerie) inclusa nelle `resources` Tauri: avvio rapido, controllo esatto del PID, nessun prerequisito Python per l'utente finale.
  - Nessuna modifica alla logica di `ChatService`, `MemoryManager`, `OllamaProvider` o `VoiceService`.
  - Nessun modello AI incluso nell'installer.

## Cartella dati persistente

Su Windows i dati dell'utente risiedono fuori dalla cartella di installazione, così gli aggiornamenti non li cancellano mai:

```text
%LOCALAPPDATA%\JARVIS\
├── memory\         # Memoria personale persistente
├── settings\       # Impostazioni locali
├── database\       # Futuri database locali (es. SQLite)
├── voice_models\   # Futuri modelli vocali STT/TTS locali (V3/V4)
└── logs\
    └── backend.log # Log del backend FastAPI gestito da Tauri
```

Il percorso viene creato automaticamente sia da `src-tauri/src/storage.rs` sia dal backend tramite la variabile d'ambiente `JARVIS_DATA_DIR`.

## Generazione dell'installer Windows `.exe` (NSIS)

Il workflow `.github/workflows/windows-release.yml` gira su `windows-latest` e:

1. Installa le dipendenze frontend usando il lockfile bloccato del repository (`bun install --frozen-lockfile`).
2. Compila il backend Python con PyInstaller `--onedir` (`backend/packaging/jarvis_backend.spec`).
3. Esegue uno **smoke test reale** avviando `jarvis-backend.exe` e verificando `GET /api/v1/health`.
4. Compila il frontend SPA (`npm run build:tauri`) e genera l'installer NSIS `.exe` (`currentUser`, italiano/inglese) con Tauri 2.
5. Carica l'installer come artifact scaricabile dalla pagina Actions.
6. Quando si pubblica un tag `v*` (es. `v0.1.0`), crea automaticamente una bozza di **GitHub Release** con l'installer `.exe` allegato.

## Aggiornamenti automatici futuri (non ancora attivati)

L'architettura è già predisposta per `tauri-plugin-updater` su GitHub Releases:

1. Generare una coppia di chiavi Ed25519 (`npx tauri signer generate`) e salvare la chiave privata solo nei Secret di GitHub (`TAURI_SIGNING_PRIVATE_KEY` e `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`).
2. Decommentare `tauri-plugin-updater` e `tauri-plugin-process` in `src-tauri/Cargo.toml` e `src-tauri/src/lib.rs`, e impostare `updater_ready: true`.
3. Configurare `plugins.updater` in `src-tauri/tauri.conf.json` con la chiave pubblica e l'endpoint `latest.json` delle GitHub Releases.
4. Decommentare le variabili di firma nel workflow `.github/workflows/windows-release.yml`.

## Note su Python

Il workflow GitHub Actions compila il bundle Python isolato utilizzando **Python 3.13** su `windows-latest`, così il pacchetto è completamente indipendente dal Python 3.14.4 installato localmente e pronto per le future dipendenze native vocali (V3). `backend/pyproject.toml` mantiene la compatibilità sia con Python 3.11–3.13 sia con Python 3.14 (`pyinstaller>=6.15.0`).
