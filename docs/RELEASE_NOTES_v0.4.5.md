# JARVIS Desktop — Release Notes v0.4.5

Data preparazione: **2026-12-28**  
Titolo release: **Universal Reasoning, Adaptive Computer Autonomy, Persistent Intelligence & Voice Sync Fix**

> Nota di trasparenza: questa release è preparata nel repository (`0.4.5` coerente su frontend, Tauri/Rust, backend Python e workflow CI). Nessun commit, push, tag o release GitHub è stato eseguito da questo container Linux.

---

## Novità principali

### 1. Universal Reasoning & Adaptive Execution
- **Ragionamento semantico guidato dall'obiettivo** (`backend/app/services/universal_computer.py`):
  - Introdotti `ReasoningContext`, `ExecutionOutcome`, `should_consult_planner()`, `plan_goal()`, `_validate_actions()` e `replan_after_failure()`.
  - `should_consult_planner()` supera il gating rigido basato solo su parole chiave, saltando saluti banali e domande puramente teoriche mentre attiva il planner locale sulle richieste operative reali (anche colloquiali, indirette o mai viste prima).
  - `plan_goal()` fornisce al modello locale cronologia conversazionale (`history`), riepilogo memoria (`memory_summary`), cartelle autorizzate (`allowed_roots`), hint di sistema e catalogo reale del `ToolRegistry`, scartando qualunque strumento inesistente o argomento non valido.
  - `replan_after_failure()` esegue un tentativo singolo e sicuro di auto-correzione usando errore e suggerimenti reali restituiti dal tool fallito.
  - Mantenuta retrocompatibilità con `looks_like_computer_request()` e `discover_actions()`.
- **Integrazione adattiva nel bridge chat** (`backend/app/services/chat_actions.py`, `backend/app/services/chat.py`):
  - `ChatActionContext` ora espone `outcomes: list[ExecutionOutcome]` e la proprietà `overall_status` (`none`, `succeeded`, `partial`, `failed`, `awaiting_approval`, `impossible`), riportati anche in `format_for_prompt()`.
  - `run_for_message()` accetta `history` e `memory_summary` (con fallback `TypeError` per mock legacy in `ChatService`).
  - Introdotti `_normalize_history()`, `_is_recoverable_status()` e `_try_adaptive_recovery()`: non viene mai ritentata un'azione bloccata da `awaiting_approval`, `denied`, `rate_limited`, `kill_switch_active` o `internet_disabled`.
  - Recovery adattivo cablato sia sul fallimento deterministico di `os.open_app` sia sulla pianificazione dinamica `plan_goal()`.
  - `DEFAULT_SYSTEM_PROMPT` aggiornato per un comportamento più naturale da assistente personale orientato all'obiettivo.

### 2. Permessi persistenti non ripetitivi & modalità di autonomia
- **`backend/app/security/permissions.py` e `backend/app/api/v1/permissions_api.py`**:
  - Estesa `DIRECT_USER_CHAT_ALLOWLIST` con gli strumenti read-only sicuri vincolati a `PathGuard`: `fs.list`, `fs.read`, `fs.search`, `fs.find_duplicates`, `dev.inspect`, `dev.git_status`, `dev.git_diff`.
  - Aggiunto `autonomy_mode` (`conservative`, `balanced`, `autonomous`) in `PermissionManager` (`__init__`, proprietà `.autonomy_mode`, `.configure()` e `status_snapshot()`).
  - Introdotto `persistent: bool = False` in `create_grant()` ed esposto su `GrantCreatePayload` (`POST /api/v1/permissions/grants`): grant senza scadenza consentiti **solo** per operazioni `LOW`/`MEDIUM` richieste esplicitamente da UI utente (`user_ui`).
  - `decide_approval(..., allow_always=True)` abilita la persistenza quando `autonomy_mode` è `balanced` o `autonomous`.
  - **Invarianti di sicurezza intatti:** operazioni `HIGH`, `shell`, `security`, contesti `tainted` e chiamanti non-`user_ui` non possono mai ottenere grant persistenti né aggirare la conferma esplicita da GUI o il Kill Switch globale.

### 3. Persistenza atomica impostazioni, voce e Wake Word
- **`backend/app/settings_store.py`**:
  - Aggiunti default e validazione con clamp per `wake_word_threshold` (default `0.35`, intervallo `0.15–0.95`), `follow_up_window_s` (default `18.0`, intervallo `5.0–120.0`) e `autonomy_mode` (default `balanced`).
- **`backend/app/voice/providers/installer.py`**:
  - `save_persisted_voice_config()` ora esegue `fh.flush()` e `os.fsync(fh.fileno())` prima della sostituzione atomica `tmp.replace()`.
- **`backend/app/main.py` e `backend/app/api/v1/settings_api.py`**:
  - All'avvio, se `voice.json` è assente o vuoto (`0 byte`), il backend ripristina i parametri voce da `app_settings.json` (`voice`, `voice_mode`, `voice_language`, `tts_voice`, `tts_speed`, `tts_volume`, `microphone_device_id`, `voice_max_audio_seconds`, `vad_threshold`, `voice_engine`).
  - Ripristino e sincronizzazione live di `autonomy_mode` (`PermissionManager`), `wake_word_threshold` (`LocalWakeWordEngine`) e `follow_up_window_s` (`VoiceTurnManager`).
- **`src/components/jarvis/voice-settings-panel.tsx`**:
  - Aggiunto campo persistito `follow_up_window_s` e reset pulito di `thresholdDraft` al ricaricamento.
  - Aggiunta opzione fallback `Microfono salvato (temporaneamente non collegato)` per non perdere visivamente un microfono salvato se scollegato temporaneamente.

### 4. Fix sincronizzazione live Wake Word (`privacy_or_mic_disabled`)
- `POST /api/v1/voice/config` e `POST /api/v1/voice/mode` ora sincronizzano immediatamente `voice_turn_manager` (`voice_enabled`, `wake_word_enabled`, `microphone`) e persistono `microphone`, `wake_word_threshold` e `follow_up_window_s` in `AppSettingsStore`.
- `POST /api/v1/voice/wakeword/detect` restituisce `blocked_by` e `detail` esplicito in italiano insieme a `reason="privacy_or_mic_disabled"`.
- Frontend (`voice-api.ts`, `use-voice-assistant.ts`, `voice-settings-panel.tsx`): aggiunto interruttore **«Consenti microfono locale»**, invio esplicito di `voice_enabled`, refresh immediato di `sessionState`/health con pulizia errori obsoleti e riepilogo `Flag sessione backend: voce ON/OFF · mic ON/OFF · wake word ON/OFF`.

---

## Pubblicazione Windows (GitHub Actions)
- Versione allineata a **`0.4.5`** in `package.json`, `backend/pyproject.toml`, `backend/app/__init__.py`, `src-tauri/tauri.conf.json`, `src-tauri/Cargo.toml`, `src/lib/jarvis/store.tsx`, `src/components/jarvis/shell.tsx`, `src/components/jarvis/agents.tsx`, `src/components/jarvis/tasks.tsx` e `.github/workflows/windows-release.yml`.
- Preservati intatti `vite.config.ts`, `bun.lock`, le devDependencies `@lovable.dev/*`, la migrazione DB v4 (`schema.py`) e le release notes storiche (`v0.4.3`, `v0.4.4`).
- Per compilare e pubblicare la build firmata Windows 11, eseguire push su GitHub e creare il tag `v0.4.5` (o avviare manualmente il workflow *Windows Release*).

---

## Test, limiti residui e verifiche in attesa
- Nuovi test automatici di generalizzazione, recovery e persistenza in `backend/tests/test_v045_reasoning_and_persistence.py`.
- **Non ancora eseguibili in questo container Linux (PENDING su Windows 11 / GitHub Actions):**
  - Esecuzione end-to-end del planner semantico con **Ollama reale** (nei test automatici vengono usati provider simulati).
  - Wake Word «Jarvis» reale con microfono fisico Windows 11 e `openWakeWord` ONNX.
  - Controllo reale Win32/UWP, UI Automation, Core Audio, OCR nativo e compilazione nativa `cargo`/Tauri + PyInstaller.
- **Limite UI minore noto:** `autonomy_mode` è completamente gestito e persistito lato backend/API, ma non dispone ancora di un selettore dedicato in `autonomy-panel.tsx`.
