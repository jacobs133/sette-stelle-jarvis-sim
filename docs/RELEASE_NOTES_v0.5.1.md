# JARVIS Desktop Windows v0.5.1 — Release Notes

## Panoramica

**JARVIS v0.5.1** consolida ed estende il motore di autonomia locale introdotto in v0.5.0 con un'architettura clean-room indipendente (nessun codice, modello o asset di terze parti copiato), risolvendo quattro bug concreti individuati durante l'audit del sorgente e rafforzando percezione, azione, orchestrazione, browser isolato, adattatori applicativi e coesistenza vocale.

---

## Bug risolti

1. **Filtro `scheduled_items` sempre vuoto**: backend (`GET /api/v1/computer/status`) e UI (`ComputerActivityPanel`) interrogavano `status="pending"` invece del valore valido dello schema SQLite v5 (`"scheduled"`). Corretto su entrambi i lati.
2. **Routing incompleto di `WindowsUiAutomationTool`**: le azioni `get_bounds`, `focus_element` e `set_value` erano dichiarate e implementate nello script PowerShell UIA ma non venivano instradate a `_run_uia_ps()`, ricadendo su `EnumWindows`. Instradamento corretto.
3. **Persistenza `task_steps.stage` e `task_steps.evidence`**: le colonne già presenti nello schema SQLite v5 venivano scartate da `OperationsStore.insert_task_step()` / `update_task_step()` / `_format_task_step_row()`. Ora vengono salvate (con redazione segreti), restituite dalle API e mostrate nella UI.
4. **Accoppiamento forzato Wake Word / Push-to-Talk**: `wake_word_enabled` veniva sovrascritto da `voice_mode == "wake_word"` all'avvio e sulle chiamate `POST /voice/config` e `POST /voice/mode`. Ora è gestito e persistito indipendentemente consentendo la coesistenza di Wake Word e Push-to-Talk.

---

## Nuove capacità architetturali

- **Percezione (`backend/app/tools/computer_perception.py`)**:
  - `UIElement` esteso con `visible`, `is_password`, `sensitive`, `patterns`, `confidence` e redazione automatica dei valori sensibili/password.
  - `PerceptionSnapshot` esteso con `dpi_scaling`, `monitors` (incluse coordinate negative), `screenshot_size`, `confidence` e `provider_errors`.
  - Helper di conversione coordinate `screenshot_to_screen()` / `screen_to_screenshot()` e calcolo virtual screen `compute_virtual_screen_bounds()`.
  - `resolve_target()` con priorità deterministica (`uia_ref` → `automation_id` → `uia_tree` → `ocr_bbox` → `vision_localization` → `screenshot_coords`), supporto ordinali/posizionali IT/EN (`primo`/`secondo`/`a destra`/...) e rilevamento ambiguità con domanda di chiarimento concisa.
  - `ScreenMemory` a breve termine (buffer limitato, redatto, mai salvato nella memoria personale permanente).
  - `PerceptionScheduler` leggero per evitare catture ridondanti.
- **Azioni Windows (`ui_automation_tool.py`, `computer_autonomy.py`)**:
  - Aggiunte azioni finestra `snap_window` (`left`, `right`, `top`, `bottom`, `maximize`, `restore`) e `move_to_monitor` compatibili con monitor a coordinate negative.
  - Aggiunte azioni `move`, `mouse_down`, `mouse_up`, tracciamento esplicito tasti/pulsanti premuti con rilascio garantito su errore/Kill Switch e validazione bounding box dello schermo virtuale multi-monitor.
- **Esecuzione autonoma & ragionamento (`orchestrator.py`, `universal_computer.py`, `repository.py`)**:
  - Classificazione strutturata dei fallimenti (`classify_failure`).
  - Controllo live dei task in corso/pausa tramite `instruct_task()` (`POST /api/v1/tasks/{task_id}/instruct`).
  - Verifica esplicita prima del completamento (rifiuta stato `completed` se uno step ha `verification_status="failed"`).
  - `ConfidenceVector` a 6 assi con politica deterministica di escalation (`evaluate_confidence_escalation`: la confidenza non aggira mai `PermissionManager`).
  - Selezione a due livelli `choose_reasoning_tier()` (`fast` / `main`).
- **Browser isolato & adattatori applicativi (`browser_adapter.py`, `app_adapters.py`)**:
  - Snapshot `accessibility_tree()` (ARIA / DOM fallback), `scroll()`, `page_state()` e `history()` limitata su `IsolatedBrowserAdapter` (sempre `tainted=True, taint_sources=['web']`).
  - Nuovo `ApplicationAdapterRegistry` modulare per Spotify, Chrome/Edge, Discord (solo bozza locale, mai invio automatico) ed Esplora file/Office (confinato a `PathGuard`).
- **Voce & benchmark STT italiano (`voice/benchmark.py`, `voice.py`, `use-voice-assistant.ts`)**:
  - Coesistenza indipendente tra Push-to-Talk e Wake Word persistita tra i riavvii.
  - Harness locale onesto per calcolo WER/CER italiano e ispezione disponibilità pacchetti (`faster_whisper`, `sherpa_onnx`, `parakeet_tdt_06b_ultra`) senza metriche inventate.
- **UI & API**:
  - Nuovi endpoint: `GET /api/v1/computer/perception/status`, `POST /api/v1/computer/perception/snapshot`, `POST /api/v1/computer/perception/resolve`, `GET /api/v1/computer/perception/history`, `GET /api/v1/computer/adapters`, `POST /api/v1/tasks/{task_id}/instruct`, `GET /api/v1/web/browser/state`, `GET /api/v1/web/browser/history`, `POST /api/v1/web/browser/accessibility`, `POST /api/v1/web/browser/scroll`, `GET /api/v1/voice/stt/benchmark`.
  - `ComputerActivityPanel` mostra riepilogo percezione (monitor, memoria schermo, DPI) e adattatori applicativi; `TasksPage` mostra `stage`/`evidence` e modulo di istruzione live per task attivi/in pausa.

---

## Limiti di verifica in questo ambiente

Le verifiche eseguite nel container Linux coprono sintassi Python, unit test con stub stdlib, typecheck TypeScript, test frontend Vitest, build e lint del frontend. Restano **da validare realmente su Windows 11**:
- UI Automation nativa (`System.Windows.Automation`), pattern `IsPassword`/`IsOffscreen` e `EnumDisplayMonitors`.
- `snap_window`, `move_to_monitor`, `InputControlTool` su configurazioni multi-monitor reali con scaling DPI misto.
- Microfono reale, Wake Word `openWakeWord` e benchmark STT italiano con campioni audio locali.
- Browser isolato Playwright reale e backend Ollama locale (es. Qwen 3.5 27B su RTX 4090).
- Build Tauri/PyInstaller/NSIS e firma updater (nessun toolchain Rust/Cargo né repository `.git` in questo ambiente).
