mod backend;
mod ollama;
mod storage;

use std::path::PathBuf;
use std::sync::Mutex;

use serde::Serialize;
use tauri::{AppHandle, Manager, RunEvent, State};

use backend::BackendManager;
use ollama::{check_ollama as probe_ollama, resolve_ollama_endpoint, OllamaStatus};

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DesktopRuntimeStatus {
    pub backend_state: String,
    pub backend_url: String,
    pub backend_port: Option<u16>,
    pub backend_pid: Option<u32>,
    pub backend_managed: bool,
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
        backend_error: snap.error,
        data_dir: state.data_dir.display().to_string(),
        ollama,
        app_version: app.package_info().version.to_string(),
        // Predisposizione per il futuro tauri-plugin-updater (GitHub Releases).
        updater_ready: false,
    }
}

#[tauri::command]
fn get_runtime_status(app: AppHandle, state: State<'_, AppState>) -> DesktopRuntimeStatus {
    build_status(&app, &state)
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
        // Futuro hook per aggiornamenti automatici (da attivare con chiavi Ed25519 in T6):
        // .plugin(tauri_plugin_updater::Builder::new().build())
        // .plugin(tauri_plugin_process::init())
        .setup(|app| {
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
            restart_backend,
            check_ollama,
            get_data_dir,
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
