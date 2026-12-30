# JARVIS Desktop v0.5.2 — Critical Autonomy Engine Repair

**Data:** 2026-12-30  
**Tipo release:** Riparazione strutturale di sicurezza, percezione Windows, controllo input, orchestrazione e onestà operativa.

> **Nota di verifica:** Questa release è stata modificata e verificata con test unitari/contratto in ambiente Linux (Python 3.11 stdlib + toolchain Node/Vitest). I comportamenti che richiedono Windows 11 reale, Win32/UIA, PowerShell, Ollama locale, Playwright/Edge/Chrome, microfono/audio e build Tauri/Cargo **non sono stati eseguiti qui** e devono essere validati tramite la checklist QA Windows 11 riportata sotto. Nessun push o release GitHub è stato eseguito.

## Cosa è stato corretto

### Sicurezza, Permission Manager e Kill Switch
- **`ToolExecutionEngine`**: la valutazione permessi (`permissions.evaluate`) è ora **fail-closed** (`status="denied"`, `error_code="permission_evaluation_error"`, `risk_level="high"`, audit critico `permission.evaluation_failed`). L'esecuzione del tool ora gareggia contro l'evento del Kill Switch (`FIRST_COMPLETED`) per interrompere immediatamente azioni bloccate, restituire `status="kill_switch_active", cancelled=True` e chiamare `release_all_inputs()`.
- **`IsolatedBrowserAdapter`**: `_on_kill_switch` è ora asincrono e attende `self.close()` dentro il budget del Kill Switch.
- **`web_api.py` & `permissions.py`**: aggiunte le voci `browser.*` canoniche a `OPERATION_RISK_REGISTRY` e controlli `pm.evaluate(...)` su screenshot, stato pagina, albero accessibilità, scroll ed estrazione.
- **`_resolve_explorer_folder()`**: ora valida anche le cartelle standard (`Download`, `Desktop`, `Documenti`, ecc.) tramite `PathGuard` prima dell'apertura.

### Percezione Windows, DPI, multi-monitor e controllo input
- **Nuovo modulo `backend/app/tools/win32_helpers.py`**: definisce la struttura Win32 `INPUT` corretta a 64 bit (`40` byte x64 / `28` byte x86), consapevolezza DPI per-monitor (`SetProcessDpiAwarenessContext(-4)`), calcolo `get_monitor_info_for_window(hwnd)`, `verify_foreground_window`, `run_powershell_utf8` e normalizzazione JSON PowerShell con rimozione BOM UTF-8.
- **`computer_perception.py` & `ui_automation_tool.py`**: UI Automation ora risolve `FromHandle(GetForegroundWindow())` con walk-up fallback anziché il solo controllo con focus, legge il `$dpiScale` reale, blocca `set_value` sui campi password, verifica `ValuePattern` e `HasKeyboardFocus`, usa il monitor reale della finestra in `snap_window` e verifica `IsIconic`/`IsZoomed`/`SetWindowPos`/foreground.
- **`computer_autonomy.py`**: `InputControlTool` usa la struct `SendInput` corretta a 40 byte (x64), verifica i valori di ritorno di `SetCursorPos` e `SendInput`, riporta `events_sent`, `input_struct_size` e `verified`; OCR, clipboard e volume usano PowerShell UTF-8; `AppActionTool` valida le azioni tramite `ApplicationAdapterRegistry` (bozze Discord senza invio automatico).
- **`system_tools.py`, `spotify_control.py`, `app_launcher.py`**: UTF-8 e rimozione BOM su chiamate PowerShell/`tasklist`/`taskkill`; eliminati i falsi `ok=True` su avvio app non verificato, chiusura con 0 processi e fallback URI Spotify senza `auto_play`.

### Autonomia, orchestrazione e onestà delle risposte
- **`universal_computer.py`**: aggiunto `canonicalize_execution_status()`, esteso `verify_tool_result()` con verifiche concrete per `os.open_app`, `os.close_app`, `fs.write`, `fs.mkdir`, `fs.read`, `os.ui_automation`, `os.input_control`, `os.app_action`, `browser.*` e cancellazione; aggiunti `build_honest_guard_note()` e `apply_honest_execution_guard()` per intercettare frasi di completamento non supportate dal backend.
- **`chat_actions.py`**: introdotto `_record_outcome()` collegato a tutti gli handler principali così `ctx.outcomes` riflette sempre gli esiti verificati reali; lo step 18 consente il concatenamento del planner su richieste multi-step (`"poi"`, `"dopo"`, `"infine"`) in assenza di approvazioni pendenti o Kill Switch.
- **`chat.py`**: sia `send_message()` sia `stream_message()` applicano la guardia di onestà post-generazione prima di salvare o concludere la risposta.
- **`orchestrator.py`**: introdotto `_merge_checkpoint()` per non sovrascrivere `live_instructions` injectate con `instruct_task()`; le istruzioni live vengono lette e confermate con messaggio/evento; eliminato il finto completamento per step senza tool (ora sintetizza esiti reali a monte); Kill Switch marca step attivi e task come `cancelled` anziché `paused`; task con step parziali/non verificati risultano `partially_completed`.

### Browser isolato e adattatori applicativi
- **Nuovo modulo `backend/app/tools/browser_tools.py`**: registrati nel `ToolRegistry` tutti i 18 tool `browser.*` con `produces_taint=("web",)` e stato `unavailable` onesto quando Playwright/browser/`JARVIS_DATA_DIR` mancano.
- **`specialists.py`**: aggiunti i tool browser sicuri/sola lettura/navigazione all'allowlist dell'agente `research` (le azioni `HIGH` come `browser.click`, `browser.fill`, `browser.download`, `browser.interact` restano escluse).
- **`main.py`**: collegati `active_browser`, `active_app_adapters` e `active_perception` al registro tool, agli strumenti di autonomia e a `ChatActionBridge`.

## Limiti noti
- `browser.download` espone il contratto `ToolAdapter` ma riporta onestamente `unavailable` (`download_not_supported`) finché il metodo di download guidato non sarà implementato su `IsolatedBrowserAdapter`.
- La verifica su `type_text` controlla gli eventi accettati da `SendInput` (`events_sent`), non l'eventuale filtro UAC o finestra elevata di destinazione.
- Il barge-in e la coesistenza vocale continua richiedono test con microfono/altoparlanti reali su Windows 11.

## Checklist QA obbligatoria su Windows 11

- [ ] **UI Automation**: su Blocco note / Edge / Esplora file verificare `list_ui_elements`, `get_bounds`, `focus_element`, `set_value` (verifica readback) e blocco esplicito su campi password.
- [ ] **DPI e multi-monitor**: con scaling 125%/150% e 2 monitor (incluso monitor con coordinate negative), verificare `active_window`, `snap_window` e `move_to_monitor`.
- [ ] **Mouse e tastiera (`SendInput` x64)**: confermare `input_struct_size == 40`, movimento cursore, click e `type_text` con verifica di `events_sent == len(text) * 2` e rilascio tasti al termine/interruzione.
- [ ] **Esplora file & `PathGuard`**: verificare apertura cartelle autorizzate (`Download`, `Desktop`, `Documenti`) e rifiuto onesto di cartelle non autorizzate.
- [ ] **File create/read**: testare `fs.mkdir`, `fs.write` e `fs.read` verificando evidenza di percorso/contenuto e blocco fuori da `PathGuard`.
- [ ] **Browser isolato Playwright**: installare Playwright e verificare `browser.open`, `browser.navigate`, `browser.search`, `browser.page_state`, `browser.accessibility`, `browser.extract`, `browser.scroll`, gestione schede e `browser.list_downloads`; verificare richiesta approvazione GUI per `browser.click`/`browser.fill`.
- [ ] **Spotify**: verificare che il fallback desktop senza `auto_play` riporti `partially_completed` e non `succeeded`.
- [ ] **Kill Switch**: durante un task/tool attivo e con browser isolato aperto, attivare il Kill Switch e confermare arresto immediato, chiusura browser, stato task/step `cancelled` e rilascio input.
- [ ] **Permission Manager (HIGH GUI)**: tentare chiusura app, clipboard, `powershell` e click/input da chat; confermare che restano in `awaiting_approval` senza esecuzione automatica né approvazione vocale.
- [ ] **Istruzioni live (`instruct_task`)**: inviare un'istruzione durante un task multi-step e verificare che resti nel checkpoint, compaia il messaggio `instruction_acknowledged` e venga inclusa nella sintesi finale.
- [ ] **Onestà delle risposte**: provare richieste fallite/bloccate/non verificate in chat (normale e streaming) e confermare che la risposta non dichiari successi inesistenti.
- [ ] **Voce (barge-in & coesistenza)**: verificare interruzione TTS mentre JARVIS parla e coesistenza Wake Word + Push-to-Talk.
- [ ] **Release/Firma/Updater**: eseguire build Tauri Windows 11, installer NSIS, firma Ed25519 e test aggiornamento automatico dalla release GitHub reale.
