# JARVIS Desktop Windows v0.4.6 — Release Notes

**Titolo:** *Universal Execution Reliability, Real Multi-Provider Search, Known Folders PathGuard, Verified Spotify Control & Wake Word Reliability*  
**Versione:** `0.4.6` (aggiornamento da `0.4.5`)  
**Stato ambiente di build:** Preparata e verificata automaticamente in container Linux (test E2E Windows 11, Ollama reale, Spotify Desktop e microfono fisico restano **PENDING** dopo push/tag e build Windows).

## Principali novità e correzioni alla radice

### 1. Universal Task Execution Engine con verifica reale
- Distinzione rigorosa tra intento riconosciuto, piano generato, strumento invocato, azione eseguita, risultato osservato e attività verificata (`ExecutionOutcome` con `stage`, `verified`, `evidence`, e proprietà canonica `canonical_status`: `completed` / `partially_completed` / `failed` / `awaiting_approval` / `unavailable`, preservando compatibilità interna con `overall_status`).
- Nuovo helper `verify_tool_result()` in `backend/app/services/universal_computer.py`: nessuna operazione (es. ricerca web con 0 risultati o apertura URI Spotify senza conferma di riproduzione) viene mai dichiarata completata senza evidenza reale.
- Prompt anti-allucinazione rafforzati in `chat.py` e `chat_actions.py` con eliminazione del gergo interno (`Path Guard`, `ToolRegistry`) dalle risposte all'utente finale.

### 2. Ricerca web reale multi-provider & browser isolato
- Riscritto `backend/app/web/search_provider.py` con catena resiliente HTTPS (anti-SSRF via `WebPolicy`): **SearXNG** (se configurato) → **DuckDuckGo HTML** → **DuckDuckGo Lite** → **Browser isolato Playwright** (se installato) → **Wikipedia Search API** (`it` / `en`).
- Cablato `active_browser` a `SearXNGSearchProvider` e `ChatActionBridge` in `backend/app/main.py`.
- `IsolatedBrowserAdapter` (`backend/app/web/browser_adapter.py`) esteso con chiusura best-effort dei banner cookie e `search_web()`.
- Non restituisce **mai** `ok=True` su 0 risultati (`verified=False`, `status="no_results"|"unavailable"`, audit `attempts`). Tutti i risultati restano marcati `tainted=True, taint_sources=["web"]`.

### 3. Risoluzione universale cartelle Windows 11 (`PathGuard` pulito)
- Nuovo modulo `backend/app/tools/windows_paths.py`: risolve `Downloads`, `Desktop`, `Documents`, `Pictures`, `Videos`, `Music` tramite `SHGetKnownFolderPath` → Registro `User Shell Folders` → variabili d'ambiente / OneDrive → `Path.home()`.
- `main.py` popola le radici standard utente esistenti quando `allowed_roots` non è esplicitamente configurato; corretto il bug in `settings_api.py` che sovrascriveva `allowed_roots=[]` salvando altre impostazioni.
- `fs_tools.py` e `computer_autonomy.py` risolvono alias naturali (`Download`, `Scrivania`, `Documenti`, ecc.) prima della validazione `PathGuard` (mai bypass) e restituiscono errori italiani chiari senza esporre codici interni.

### 4. Controllo Spotify verificabile
- Nuovo modulo `backend/app/tools/spotify_control.py` integrato in `AppActionTool`:
  - `score_track_match()` per verifica semantica titolo/artista/album.
  - Lettura e controllo reale tramite **Windows Media Session (GSMTC)** via PowerShell non-admin (`now_playing`, `play`, `resume`, `pause`, `next`, `prev`).
  - Supporto opzionale a **Spotify Web API** solo se l'utente fornisce localmente un token `SPOTIFY_ACCESS_TOKEN` (nessuna chiave hardcoded).
  - Fallback URI desktop `spotify:search:` rigorosamente onesto: se Windows Media Session non conferma l'avvio del brano, restituisce `partially_completed` / `verified=False` invece di dichiarare successo.

### 5. Affidabilità Wake Word «Jarvis»
- Backend `backend/app/voice/providers/wakeword.py`:
  - Pre-elaborazione PCM s16le (`_preprocess_pcm_s16le`) con rimozione DC offset, calcolo RMS/SNR e normalizzazione delicata solo sopra soglia vocale (mai amplificazione del rumore di fondo).
  - Calibrazione rumore ambiente (`calibrate_noise()`), persistita su `app_settings.json` tramite `POST /api/v1/voice/wakeword/calibrate` (`wake_word_noise_floor`).
  - Conferma multi-frame anti-falsi-positivi (`wake_word_confirmation_frames`, default `2`, range `1–5`) con trigger immediato solo su spike ad alta confidenza (`threshold + 0.22`).
  - Trasparenza esplicita su `model_target` (`hey_jarvis` vs `jarvis_custom`) e `matches_standalone_jarvis`: il modello openWakeWord predefinito è `hey_jarvis` inglese, non un modello italiano custom per il solo «Jarvis».
  - Hook `set_secondary_verifier()` per eventuale verifica locale secondaria (es. STT offline) sui punteggi borderline.
- Frontend (`voice-audio.ts`, `voice-api.ts`, `use-voice-assistant.ts`, `voice-settings-panel.tsx`):
  - `echoCancellation: true`, `noiseSuppression: true`, `autoGainControl: false`.
  - Ricampionamento continuo con filtro anti-aliasing passa-basso a 2 tap + interpolazione lineare.
  - Buffer pre-roll di 1 chunk per non tagliare la consonante iniziale di «Jarvis».
  - Pulsante **«Calibra rumore ambiente»**, livello segnale microfono live (RMS/SNR), indicazione onesta `model_target` e slider frame di conferma.

## Sicurezza e compatibilità
- Preservati invariati `PermissionManager`, conferma GUI monouso `HIGH`, `PathGuard`, `KillSwitchController`, anti-SSRF, browser isolato, PowerShell non-admin, taint escalation e nessun `shell=True`.
- Preservati intatti `vite.config.ts`, `bun.lock`, devDependencies `@lovable.dev/*`, migrazione DB v4 e release notes storiche (`v0.4.0`–`v0.4.5`).

## Limiti noti e verifiche ancora PENDING
- **Nessuna directory `.git` nel container:** commit, push, tag `v0.4.6` e release GitHub vanno eseguiti dall'ambiente locale o CI.
- **Modello Wake Word custom italiano:** non è incluso un file `jarvis.onnx` addestrato sul solo «Jarvis» italiano; finché non viene copiato localmente un modello custom in `voice_models/wakeword/`, il motore usa `hey_jarvis` segnalandolo esplicitamente nella UI.
- **Spotify Web API opzionale:** senza token locale `SPOTIFY_ACCESS_TOKEN`, la selezione/avvio automatico da ricerca URI dipende da Spotify desktop e Windows Media Session.
- **UI `autonomy_mode`:** resta ancora da aggiungere un selettore dedicato in `autonomy-panel.tsx`.
- **Verifiche Windows 11 E2E (PENDING):** pronuncia reale microfono Windows 11, Spotify desktop + GSMTC, Known Folders con OneDrive, Playwright browser isolato, Ollama reale, build Tauri/Rust (`cargo`) e packaging PyInstaller.
