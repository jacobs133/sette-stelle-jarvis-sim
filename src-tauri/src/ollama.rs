use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde::Serialize;

pub const DEFAULT_OLLAMA_ENDPOINT: &str = "http://127.0.0.1:11434";

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct OllamaStatus {
    pub available: bool,
    pub endpoint: String,
    pub models: Vec<String>,
    pub error: Option<String>,
    pub checked_at: String,
}

fn timestamp_now() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    secs.to_string()
}

pub fn resolve_ollama_endpoint() -> String {
    std::env::var("JARVIS_OLLAMA_URL")
        .ok()
        .map(|v| v.trim().trim_end_matches('/').to_string())
        .filter(|v| !v.is_empty())
        .unwrap_or_else(|| DEFAULT_OLLAMA_ENDPOINT.to_string())
}

/// Verifica la disponibilità di Ollama senza avviare download automatici di modelli.
pub fn check_ollama(endpoint: &str) -> OllamaStatus {
    let clean_endpoint = endpoint.trim().trim_end_matches('/').to_string();
    let url = format!("{clean_endpoint}/api/tags");
    let agent = ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_millis(900))
        .timeout_read(Duration::from_millis(1800))
        .build();

    match agent.get(&url).call() {
        Ok(resp) => {
            let body: Result<serde_json::Value, _> = resp.into_json();
            match body {
                Ok(json) => {
                    let models = json
                        .get("models")
                        .and_then(|m| m.as_array())
                        .map(|items| {
                            items
                                .iter()
                                .filter_map(|item| item.get("name").and_then(|n| n.as_str()))
                                .map(str::to_string)
                                .collect::<Vec<_>>()
                        })
                        .unwrap_or_default();

                    OllamaStatus {
                        available: true,
                        endpoint: clean_endpoint,
                        models,
                        error: None,
                        checked_at: timestamp_now(),
                    }
                }
                Err(_) => OllamaStatus {
                    available: false,
                    endpoint: clean_endpoint,
                    models: Vec::new(),
                    error: Some("Risposta non valida ricevuta da Ollama.".to_string()),
                    checked_at: timestamp_now(),
                },
            }
        }
        Err(_) => OllamaStatus {
            available: false,
            endpoint: clean_endpoint.clone(),
            models: Vec::new(),
            error: Some(format!(
                "Ollama non è raggiungibile su {clean_endpoint}. Verifica che Ollama sia installato e avviato."
            )),
            checked_at: timestamp_now(),
        },
    }
}
