use std::fs;
use std::path::{Path, PathBuf};

use tauri::{AppHandle, Manager};

const SUBDIRS: &[&str] = &[
    "memory",
    "memory/backups",
    "memory/embeddings",
    "settings",
    "database",
    "voice_models",
    "logs",
];

/// Restituisce la cartella dati persistente dell'utente.
/// Su Windows utilizza esplicitamente `%LOCALAPPDATA%\JARVIS`, separata dalla
/// cartella di installazione così gli aggiornamenti non cancellano mai i dati.
pub fn resolve_data_dir(app: &AppHandle) -> Result<PathBuf, String> {
    #[cfg(windows)]
    {
        if let Some(local_app_data) = std::env::var_os("LOCALAPPDATA") {
            let trimmed = local_app_data.to_string_lossy().trim().to_string();
            if !trimmed.is_empty() {
                return Ok(PathBuf::from(trimmed).join("JARVIS"));
            }
        }
    }

    app.path()
        .app_local_data_dir()
        .map(|p| p.join("JARVIS"))
        .map_err(|e| format!("Impossibile risolvere la cartella dati locale: {e}"))
}

/// Crea la struttura persistente per memoria, impostazioni, database, modelli vocali e log.
pub fn ensure_data_dirs(app: &AppHandle) -> Result<PathBuf, String> {
    let base = resolve_data_dir(app)?;
    ensure_subdirs(&base)?;
    Ok(base)
}

pub fn ensure_subdirs(base: &Path) -> Result<(), String> {
    fs::create_dir_all(base)
        .map_err(|e| format!("Impossibile creare la cartella dati {}: {e}", base.display()))?;
    for sub in SUBDIRS {
        let dir = base.join(sub);
        fs::create_dir_all(&dir)
            .map_err(|e| format!("Impossibile creare la sottocartella {}: {e}", dir.display()))?;
    }
    Ok(())
}

pub fn backend_log_path(data_dir: &Path) -> PathBuf {
    data_dir.join("logs").join("backend.log")
}
