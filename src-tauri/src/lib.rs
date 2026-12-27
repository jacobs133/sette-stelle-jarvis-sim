mod backend;
mod ollama;
mod storage;
mod updater_prefs;

use std::path::PathBuf;
use std::sync::Mutex;
use std::time::Duration;

use serde::Serialize;
use tauri::{AppHandle, Manager, RunEvent, State};

use backend::{BackendConnection, BackendManager};
use ollama::{check_ollama as probe_ollama, resolve_ollama_endpoint, OllamaStatus};
use updater_prefs::{
    is_updater_configured, load_preferences, save_preferences, UpdaterPreferences,
};

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DesktopRuntimeStatus {
    pub backend_state: String,
    pub backend_url: String,
    pub backend_port: Option<u16>,
    pub backend_pid: Option<u32>,
    pub backend_managed: bool,
    pub backend_instance_id: Option<String>,
    pub backend_restart_count: u32,
    pub backend_auth_required: bool,
    pub backend_error: Option<String>,
    pub data_dir: String,
    pub ollama: OllamaStatus,
    pub app_version: String,
    pub updater_ready: bool,
}

struct AppState {
    backend: BackendManager,
    data_dir: PathBuf,
    ollama_endpoint: String,
    last_ollama: Mutex<OllamaStatus>,
}

fn build_status(app: &AppHandle, state: &AppState) -> DesktopRuntimeStatus {
    let snap = state.backend.snapshot();
    let ollama = state
        .last_ollama
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .clone();

    DesktopRuntimeStatus {
        backend_state: snap.state.as_str().to_string(),
        backend_url: snap.url,
        backend_port: snap.port,
        backend_pid: snap.pid,
        backend_managed: snap.managed,
        backend_instance_id: snap.instance_id,
        backend_restart_count: snap.restart_count,
        backend_auth_required: true,
        backend_error: snap.error,
        data_dir: state.data_dir.display().to_string(),
        ollama,
        app_version: app.package_info().version.to_string(),
        updater_ready: is_updater_configured(app),
    }
}

#[tauri::command]
fn get_runtime_status(app: AppHandle, state: State<'_, AppState>) -> DesktopRuntimeStatus {
    build_status(&app, &state)
}

/// Restituisce URL e token effimero in memoria solo dopo l'avvio verificato del backend.
#[tauri::command]
fn get_backend_connection(state: State<'_, AppState>) -> Result<BackendConnection, String> {
    state.backend.connection()
}

#[tauri::command]
fn restart_backend(app: AppHandle, state: State<'_, AppState>) -> DesktopRuntimeStatus {
    state
        .backend
        .start_async(app.clone(), state.data_dir.clone(), true);
    build_status(&app, &state)
}

#[tauri::command]
async fn check_ollama(state: State<'_, AppState>) -> Result<OllamaStatus, String> {
    let endpoint = state.ollama_endpoint.clone();
    let status = tauri::async_runtime::spawn_blocking(move || probe_ollama(&endpoint))
        .await
        .map_err(|e| format!("Errore verifica Ollama: {e}"))?;
    let mut guard = state.last_ollama.lock().unwrap_or_else(|e| e.into_inner());
    *guard = status.clone();
    Ok(status)
}

#[tauri::command]
fn get_data_dir(state: State<'_, AppState>) -> String {
    state.data_dir.display().to_string()
}

#[tauri::command]
fn get_updater_preferences(state: State<'_, AppState>) -> UpdaterPreferences {
    load_preferences(&state.data_dir)
}

#[tauri::command]
fn save_updater_preferences(
    prefs: UpdaterPreferences,
    state: State<'_, AppState>,
) -> Result<UpdaterPreferences, String> {
    save_preferences(&state.data_dir, &prefs)
}

/// Arresta in modo pulito il backend Python gestito prima dell'installazione NSIS,
/// evitando lock su `jarvis-backend.exe` o sui file DLL in uso su Windows.
#[tauri::command]
async fn prepare_for_update_install(state: State<'_, AppState>) -> Result<(), String> {
    let backend = state.backend.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend.stop();
        std::thread::sleep(Duration::from_millis(700));
    })
    .await
    .map_err(|e| format!("Impossibile arrestare il backend prima dell'aggiornamento: {e}"))?;
    Ok(())
}

pub fn run() {
    let app = tauri::Builder::default()
        // Deve essere il PRIMO plugin registrato per impedire avvii duplicati su Windows.
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.show();
                let _ = window.unminimize();
                let _ = window.set_focus();
            }
        }))
        .plugin(tauri_plugin_process::init())
        .setup(|app| {
            #[cfg(desktop)]
            if is_updater_configured(app.handle()) {
                app.handle()
                    .plugin(tauri_plugin_updater::Builder::new().build())?;
            }

            let data_dir = storage::ensure_data_dirs(app.handle())?;
            let ollama_endpoint = resolve_ollama_endpoint();
            let initial_ollama = OllamaStatus {
                available: false,
                endpoint: ollama_endpoint.clone(),
                models: Vec::new(),
                error: Some("Verifica iniziale di Ollama in corso...".to_string()),
                checked_at: "0".to_string(),
            };

            let backend = BackendManager::new();
            backend.start_async(app.handle().clone(), data_dir.clone(), false);

            app.manage(AppState {
                backend,
                data_dir,
                ollama_endpoint: ollama_endpoint.clone(),
                last_ollama: Mutex::new(initial_ollama),
            });

            // Verifica Ollama in background senza bloccare l'apertura della finestra.
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                let status = probe_ollama(&ollama_endpoint);
                if let Some(state) = handle.try_state::<AppState>() {
                    let mut guard = state.last_ollama.lock().unwrap_or_else(|e| e.into_inner());
                    *guard = status;
                }
            });

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_runtime_status,
            get_backend_connection,
            restart_backend,
            check_ollama,
            get_data_dir,
            get_updater_preferences,
            save_updater_preferences,
            prepare_for_update_install,
        ])
        .build(tauri::generate_context!())
        .expect("Errore durante l'inizializzazione di JARVIS Desktop");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            if let Some(state) = app_handle.try_state::<AppState>() {
                state.backend.stop();
            }
        }
    });
}
