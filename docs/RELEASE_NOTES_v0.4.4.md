# JARVIS Desktop — Release Notes v0.4.4

Data preparazione: **2026-12-28**  
Titolo release: **Universal Conversational Computer Control, Direct Execution & Wake Word ONNX Fix**

> Nota di trasparenza: questa release è preparata nel repository (`0.4.4` coerente su frontend, Tauri/Rust, backend Python e workflow CI). Nessun tag/release GitHub è stato pubblicato automaticamente da questo ambiente.

---

## Novità principali

### 1. Fix critico Wake Word «Jarvis» (`melspectrogram.onnx` / `embedding_model.onnx`)
- Corretto l'inoltro dei percorsi backbone ONNX (`melspec_model_path`, `embedding_model_path`) tramite `**kwargs` in `openwakeword.model.Model(...)` (evitando l'errore `NO_SUCHFILE` dentro `_internal\openwakeword\resources\models\`).
- Verifica reale della presenza di entrambi i file backbone nell'installer (`backend/app/voice/providers/installer.py`) con download/riparazione HTTPS diretta di fallback se `download_models` fallisce nelle build frozen.
- Pulsante di verifica/riparazione inline nel pannello voce e stato coerente (`installed=false` se il modello non è effettivamente caricabile).

### 2. Esecuzione diretta sicura da chat e voce
- Introdotta `DIRECT_USER_CHAT_ALLOWLIST` in `PermissionManager` per richieste umane esplicite e non contaminate (`actor="user_chat_direct"`) sugli 8 strumenti `LOW/MEDIUM` sicuri:
  - `os.open_app`, `os.app_action`, `os.media_control`, `os.list_apps`, `os.list_windows`, `os.screen_read`, `system.read`, `system.process_list`.
- Ogni esecuzione diretta viene registrata nell'audit log con esito `allowed_direct_user_chat`.
- **Invarianti di sicurezza mantenuti:**
  - `os.close_app`, `os.powershell`, `os.ui_automation`, `os.input_control`, `os.clipboard`, `fs.delete` e `system.process_kill` restano **sempre `HIGH`** con conferma esplicita monouso da GUI.
  - Agenti autonomi, contesti `tainted` (es. dati dal web) e policy esplicite `deny` restano pienamente bloccati/protetti.
  - Kill Switch globale, `PathGuard`, validazione HTTPS/anti-host privati, assenza di `shell=True` e redazione segreti invariati.

### 3. Universal Conversational Computer Control & Dynamic Action Discovery
- Nuovo modulo `backend/app/services/universal_computer.py` (`UniversalComputerPlanner`) collegato a `ToolRegistry` e `ModelProvider` locali per scoprire dinamicamente tool reali anche per richieste non coperte da pattern statici (scartando eventuali tool inventati).
- **Windows App Launcher potenziato** (`backend/app/tools/app_launcher.py`):
  - scansione cartelle reali utente (`%APPDATA%\Spotify`, `%LOCALAPPDATA%\Discord\app-*`, `WindowsApps`, `Program Files`, VS Code, Telegram, Chrome, Edge, Firefox, Steam, VLC, OBS);
  - verifica nel registro dei protocolli URI sicuri (`spotify:`, `discord:`, `steam:`, `tg:`, `whatsapp:`, `vscode:`, `ms-settings:*`);
  - refresh automatico della cache su miss, fallback multi-strategia fino a 4 candidati con dettaglio `method`/`attempts`/`fallback_used` e priorità al focus di finestre già aperte (`focus_or_launch`).
- **Nuovi flussi naturali in chat/voce:**
  - *"Jarvis, apri Spotify."* / *"Apri Discord."*
  - *"Apri Chrome e cerca informazioni sulla Ducati Panigale V4."* (ricerca diretta HTTPS in Chrome + `web.search` se Internet è abilitato)
  - *"Abbassa il volume al 30%."* (`os.media_control` `set_volume` 0–100% via `pycaw` o COM Core Audio PowerShell non-admin)
  - *"Apri la cartella Download."* (`os.app_action` `explorer/open_folder`)
  - *"Trova tutti i PDF sul desktop."* (`fs.search` vincolato a `PathGuard`)
  - *"Apri le impostazioni dello schermo."* / *"bluetooth"* / *"audio"* / *"rete"*
  - *"Chiudi tutte le finestre di Chrome."* (normalizzato a `os.close_app`, sempre `HIGH`)
  - *"Fai uno screenshot e leggi il testo"* (OCR locale `pytesseract` con fallback nativo `Windows.Media.Ocr`)
  - *"Leggi gli appunti"* / *"Copia negli appunti: ..."* (`os.clipboard`, sempre `HIGH` con redazione segreti)

---

## Pubblicazione Windows (GitHub Actions)
- Allineamento versione **`0.4.4`** su `package.json`, `backend/pyproject.toml`, `backend/app/__init__.py`, `src-tauri/tauri.conf.json`, `src-tauri/Cargo.toml`, `src/lib/jarvis/store.tsx`, `src/components/jarvis/shell.tsx`, `src/components/jarvis/agents.tsx`, `src/components/jarvis/tasks.tsx` e `.github/workflows/windows-release.yml`.
- Per pubblicare la release firmata su Windows 11, esegui push su GitHub e crea il tag `v0.4.4` (oppure avvia il workflow *Windows Release*): la pipeline compilerà backend PyInstaller (`openwakeword` incluso), bundle Tauri/NSIS, firma updater e smoke test autenticato.

---

## Verifiche eseguite e limiti residui
- **Verificato automaticamente (container Linux):** `py_compile`, `test_universal_computer_control.py` (8/8), `test_critical_fixes.py` (6/6), `test_v043_orchestration_autonomy.py` (10/10), `test_chat_actions_and_ddg.py` (4/4), `test_f2_security_and_leases.py` (5/5), `npx tsc --noEmit`, `npx vitest run` (10 file / 36 test), build Vite/Nitro ed ESLint (0 errori).
- **Da verificare su Windows 11 reale dopo l'installazione di `v0.4.4`:** riconoscimento vocale reale «Jarvis» con microfono fisico, apertura/focus app Win32/UWP, volume Core Audio `set_volume`, Esplora file, OCR `Windows.Media.Ocr` e conferma GUI su chiusura app.
