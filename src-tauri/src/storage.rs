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

/// Restituisce il percorso di un archivio numerato (1 = più recente, max = più vecchio).
pub fn backend_log_archive_path(data_dir: &Path, index: usize) -> PathBuf {
    data_dir.join("logs").join(format!("backend.{index}.log"))
}

/// Ruota `backend.log` senza mai troncare o perdere i log della sessione precedente.
///
/// Quando `rotate_on_start` è `true` (avvio/riavvio del backend) oppure il file supera
/// `max_bytes`, il log corrente viene spostato in `backend.1.log` facendo scorrere gli
/// archivi esistenti fino a `max_archives`.
pub fn rotate_backend_log(
    data_dir: &Path,
    rotate_on_start: bool,
    max_bytes: u64,
    max_archives: usize,
) -> Result<PathBuf, String> {
    let logs_dir = data_dir.join("logs");
    fs::create_dir_all(&logs_dir)
        .map_err(|e| format!("Impossibile creare la cartella log {}: {e}", logs_dir.display()))?;

    let current = backend_log_path(data_dir);
    let should_rotate = match fs::metadata(&current) {
        Ok(meta) => meta.len() > 0 && (rotate_on_start || meta.len() >= max_bytes),
        Err(_) => false,
    };

    if should_rotate && max_archives > 0 {
        let oldest = backend_log_archive_path(data_dir, max_archives);
        if oldest.exists() {
            let _ = fs::remove_file(&oldest);
        }
        for idx in (1..max_archives).rev() {
            let src = backend_log_archive_path(data_dir, idx);
            let dst = backend_log_archive_path(data_dir, idx + 1);
            if src.exists() {
                if dst.exists() {
                    let _ = fs::remove_file(&dst);
                }
                let _ = fs::rename(&src, &dst);
            }
        }
        let first_archive = backend_log_archive_path(data_dir, 1);
        if first_archive.exists() {
            let _ = fs::remove_file(&first_archive);
        }
        fs::rename(&current, &first_archive).map_err(|e| {
            format!(
                "Impossibile ruotare il log {} verso {}: {e}",
                current.display(),
                first_archive.display()
            )
        })?;
    }

    Ok(current)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rotate_preserves_previous_logs_and_bounds_archives() {
        let base = std::env::temp_dir().join(format!(
            "jarvis_log_rotate_test_{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&base);
        ensure_subdirs(&base).expect("create subdirs");

        let log_path = backend_log_path(&base);
        fs::write(&log_path, "run-1").expect("write run 1");
        rotate_backend_log(&base, true, 1024, 3).expect("rotate 1");
        assert!(!log_path.exists());
        assert_eq!(
            fs::read_to_string(backend_log_archive_path(&base, 1)).expect("read 1"),
            "run-1"
        );

        fs::write(&log_path, "run-2").expect("write run 2");
        rotate_backend_log(&base, true, 1024, 3).expect("rotate 2");
        assert_eq!(
            fs::read_to_string(backend_log_archive_path(&base, 1)).expect("read 1"),
            "run-2"
        );
        assert_eq!(
            fs::read_to_string(backend_log_archive_path(&base, 2)).expect("read 2"),
            "run-1"
        );

        fs::write(&log_path, "run-3").expect("write run 3");
        rotate_backend_log(&base, true, 1024, 3).expect("rotate 3");
        fs::write(&log_path, "run-4").expect("write run 4");
        rotate_backend_log(&base, true, 1024, 3).expect("rotate 4");

        assert_eq!(
            fs::read_to_string(backend_log_archive_path(&base, 1)).expect("read 1"),
            "run-4"
        );
        assert_eq!(
            fs::read_to_string(backend_log_archive_path(&base, 2)).expect("read 2"),
            "run-3"
        );
        assert_eq!(
            fs::read_to_string(backend_log_archive_path(&base, 3)).expect("read 3"),
            "run-2"
        );
        assert!(!backend_log_archive_path(&base, 4).exists());

        let _ = fs::remove_dir_all(&base);
    }
}
