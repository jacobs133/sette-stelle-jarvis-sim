use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use tauri::AppHandle;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdaterPreferences {
    pub auto_check_on_start: bool,
    pub auto_install: bool,
    pub check_interval_hours: u32,
}

impl Default for UpdaterPreferences {
    fn default() -> Self {
        Self {
            auto_check_on_start: true,
            auto_install: false,
            check_interval_hours: 6,
        }
    }
}

pub fn prefs_path(data_dir: &Path) -> PathBuf {
    data_dir.join("settings").join("updater.json")
}

pub fn load_preferences(data_dir: &Path) -> UpdaterPreferences {
    let path = prefs_path(data_dir);
    let Ok(raw) = fs::read_to_string(&path) else {
        return UpdaterPreferences::default();
    };
    serde_json::from_str::<UpdaterPreferences>(&raw).unwrap_or_default()
}

pub fn save_preferences(data_dir: &Path, prefs: &UpdaterPreferences) -> Result<UpdaterPreferences, String> {
    let clamped = UpdaterPreferences {
        auto_check_on_start: prefs.auto_check_on_start,
        auto_install: prefs.auto_install,
        check_interval_hours: prefs.check_interval_hours.clamp(1, 168),
    };
    let path = prefs_path(data_dir);
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("Impossibile creare la cartella impostazioni updater: {e}"))?;
    }
    let json = serde_json::to_string_pretty(&clamped)
        .map_err(|e| format!("Errore serializzazione preferenze updater: {e}"))?;
    fs::write(&path, json)
        .map_err(|e| format!("Impossibile salvare le preferenze updater: {e}"))?;
    Ok(clamped)
}

/// Restituisce `true` solo se la configurazione Tauri incorpora una chiave pubblica
/// Ed25519 valida e un endpoint HTTPS per gli aggiornamenti firmati.
pub fn is_updater_configured(app: &AppHandle) -> bool {
    let Ok(plugins_json) = serde_json::to_value(&app.config().plugins) else {
        return false;
    };
    let Some(cfg) = plugins_json.get("updater") else {
        return false;
    };
    let pubkey_ok = cfg
        .get("pubkey")
        .and_then(|v| v.as_str())
        .map(|s| {
            let trimmed = s.trim();
            !trimmed.is_empty() && !trimmed.starts_with("PLACEHOLDER_")
        })
        .unwrap_or(false);
    let endpoint_ok = cfg
        .get("endpoints")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter().any(|item| {
                item.as_str()
                    .map(|url| url.trim().starts_with("https://"))
                    .unwrap_or(false)
            })
        })
        .unwrap_or(false);
    pubkey_ok && endpoint_ok
}
