use std::collections::VecDeque;
use std::fmt;
use std::fs::OpenOptions;
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use tauri::{AppHandle, Manager};

use crate::ollama::resolve_ollama_endpoint;
use crate::storage;

const PREFERRED_PORT: u16 = 8000;
const STARTUP_TIMEOUT: Duration = Duration::from_secs(30);
const HEALTH_POLL_INTERVAL: Duration = Duration::from_millis(250);
const WATCHDOG_POLL_INTERVAL: Duration = Duration::from_secs(3);
const WATCHDOG_UNHEALTHY_THRESHOLD: u32 = 2;
const WATCHDOG_MAX_RESTARTS_IN_WINDOW: usize = 5;
const WATCHDOG_RESTART_WINDOW: Duration = Duration::from_secs(120);
const WATCHDOG_BASE_BACKOFF_SECS: u64 = 1;
const WATCHDOG_MAX_BACKOFF_SECS: u64 = 30;
const WATCHDOG_STABLE_UPTIME: Duration = Duration::from_secs(60);

const MAX_LOG_BYTES: u64 = 10 * 1024 * 1024; // 10 MiB
const MAX_LOG_ARCHIVES: usize = 10;

const DESKTOP_CORS_ORIGINS: &str = "http://tauri.localhost,https://tauri.localhost,http://localhost:3000,http://127.0.0.1:3000,http://localhost:8080,http://127.0.0.1:8080";

/// Wrapper per impedire che il token di sessione finisca accidentalmente in log o Debug output.
#[derive(Clone)]
struct SecretToken(String);

impl SecretToken {
    fn expose(&self) -> &str {
        &self.0
    }
}

impl fmt::Debug for SecretToken {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("[REDACTED]")
    }
}

fn random_hex(num_bytes: usize) -> Result<String, String> {
    let mut bytes = vec![0u8; num_bytes];
    getrandom::getrandom(&mut bytes)
        .map_err(|e| format!("Impossibile generare entropia crittografica OS: {e}"))?;
    let mut out = String::with_capacity(num_bytes * 2);
    for b in bytes {
        use std::fmt::Write;
        let _ = write!(&mut out, "{b:02x}");
    }
    Ok(out)
}

fn generate_session_token() -> Result<SecretToken, String> {
    // 32 byte = 256 bit di entropia CSPRNG.
    random_hex(32).map(SecretToken)
}

fn generate_instance_id() -> Result<String, String> {
    random_hex(16)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BackendLifecycleState {
    Starting,
    Ready,
    Restarting,
    Error,
    Stopped,
}

impl BackendLifecycleState {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Starting => "starting",
            Self::Ready => "ready",
            Self::Restarting => "restarting",
            Self::Error => "error",
            Self::Stopped => "stopped",
        }
    }
}

/// Snapshot pubblico e privo di segreti per `get_runtime_status`.
#[derive(Debug, Clone)]
pub struct BackendSnapshot {
    pub state: BackendLifecycleState,
    pub url: String,
    pub port: Option<u16>,
    pub pid: Option<u32>,
    pub managed: bool,
    pub instance_id: Option<String>,
    pub restart_count: u32,
    pub error: Option<String>,
}

/// Credenziali di sessione esposte solo tramite comando IPC dedicato (`get_backend_connection`).
#[derive(Clone, serde::Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BackendConnection {
    pub url: String,
    pub session_token: String,
    pub instance_id: String,
    pub state: String,
}

#[cfg(windows)]
struct WindowsJobObject(windows_sys::Win32::Foundation::HANDLE);

#[cfg(windows)]
unsafe impl Send for WindowsJobObject {}

#[cfg(windows)]
impl WindowsJobObject {
    fn new_kill_on_close() -> Option<Self> {
        use std::mem::size_of;
        use windows_sys::Win32::System::JobObjects::{
            CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        };

        unsafe {
            let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if handle.is_null() {
                return None;
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = SetInformationJobObject(
                handle,
                JobObjectExtendedLimitInformation,
                &info as *const _ as *const std::ffi::c_void,
                size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            );
            if ok == 0 {
                windows_sys::Win32::Foundation::CloseHandle(handle);
                return None;
            }
            Some(Self(handle))
        }
    }

    fn assign_child(&self, child: &Child) {
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::Foundation::HANDLE;
        use windows_sys::Win32::System::JobObjects::AssignProcessToJobObject;

        unsafe {
            let process_handle = child.as_raw_handle() as HANDLE;
            let _ = AssignProcessToJobObject(self.0, process_handle);
        }
    }
}

#[cfg(windows)]
impl Drop for WindowsJobObject {
    fn drop(&mut self) {
        unsafe {
            if !self.0.is_null() {
                windows_sys::Win32::Foundation::CloseHandle(self.0);
            }
        }
    }
}

struct BackendInner {
    state: BackendLifecycleState,
    url: String,
    port: Option<u16>,
    pid: Option<u32>,
    managed: bool,
    instance_id: Option<String>,
    session_token: Option<SecretToken>,
    restart_count: u32,
    crash_timestamps: VecDeque<Instant>,
    error: Option<String>,
    child: Option<Child>,
    generation: u64,
    #[cfg(windows)]
    job: Option<WindowsJobObject>,
}

#[derive(Clone)]
pub struct BackendManager {
    inner: Arc<Mutex<BackendInner>>,
}

impl BackendManager {
    pub fn new() -> Self {
        Self {
            inner: Arc::new(Mutex::new(BackendInner {
                state: BackendLifecycleState::Stopped,
                url: String::new(),
                port: None,
                pid: None,
                managed: false,
                instance_id: None,
                session_token: None,
                restart_count: 0,
                crash_timestamps: VecDeque::new(),
                error: None,
                child: None,
                generation: 0,
                #[cfg(windows)]
                job: None,
            })),
        }
    }

    pub fn snapshot(&self) -> BackendSnapshot {
        let guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        BackendSnapshot {
            state: guard.state,
            url: guard.url.clone(),
            port: guard.port,
            pid: guard.pid,
            managed: guard.managed,
            instance_id: guard.instance_id.clone(),
            restart_count: guard.restart_count,
            error: guard.error.clone(),
        }
    }

    pub fn connection(&self) -> Result<BackendConnection, String> {
        let guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        if guard.state != BackendLifecycleState::Ready {
            return Err("Il backend locale non è ancora pronto.".to_string());
        }
        let token = guard
            .session_token
            .as_ref()
            .ok_or_else(|| "Token di sessione non disponibile.".to_string())?;
        let instance_id = guard
            .instance_id
            .as_ref()
            .ok_or_else(|| "Identificativo istanza backend non disponibile.".to_string())?;
        Ok(BackendConnection {
            url: guard.url.clone(),
            session_token: token.expose().to_string(),
            instance_id: instance_id.clone(),
            state: guard.state.as_str().to_string(),
        })
    }

    pub fn start_async(&self, app: AppHandle, data_dir: PathBuf, is_restart: bool) {
        let generation = {
            let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            stop_child_locked(&mut guard);
            guard.generation = guard.generation.wrapping_add(1);
            guard.state = if is_restart {
                BackendLifecycleState::Restarting
            } else {
                BackendLifecycleState::Starting
            };
            guard.error = None;
            guard.pid = None;
            guard.port = None;
            guard.url.clear();
            guard.managed = false;
            guard.instance_id = None;
            guard.session_token = None;
            if is_restart {
                guard.crash_timestamps.clear();
            }
            guard.generation
        };

        let manager = self.clone();
        thread::spawn(move || {
            manager.supervise_loop(&app, &data_dir, generation);
        });
    }

    pub fn stop(&self) {
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        guard.generation = guard.generation.wrapping_add(1);
        stop_child_locked(&mut guard);
        guard.state = BackendLifecycleState::Stopped;
        guard.pid = None;
        guard.port = None;
        guard.url.clear();
        guard.managed = false;
        guard.instance_id = None;
        guard.session_token = None;
    }

    fn is_current_generation(&self, generation: u64) -> bool {
        let guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        guard.generation == generation
    }

    fn sleep_interruptible(&self, generation: u64, duration: Duration) -> bool {
        let deadline = Instant::now() + duration;
        while Instant::now() < deadline {
            if !self.is_current_generation(generation) {
                return false;
            }
            let remaining = deadline.saturating_duration_since(Instant::now());
            thread::sleep(remaining.min(Duration::from_millis(200)));
        }
        self.is_current_generation(generation)
    }

    fn supervise_loop(&self, app: &AppHandle, data_dir: &Path, generation: u64) {
        let mut consecutive_failures: u32 = 0;

        loop {
            if !self.is_current_generation(generation) {
                return;
            }

            let spawn_result = self.spawn_and_wait_ready(app, data_dir, generation);
            let (port, token, instance_id) = match spawn_result {
                Ok(Some(info)) => info,
                Ok(None) => return, // generation cambiata durante avvio
                Err(err) => {
                    consecutive_failures = consecutive_failures.saturating_add(1);
                    if !self.record_crash_and_should_restart(generation, consecutive_failures, &err)
                    {
                        return;
                    }
                    let backoff = compute_backoff(consecutive_failures);
                    if !self.sleep_interruptible(generation, backoff) {
                        return;
                    }
                    continue;
                }
            };

            let became_ready_at = Instant::now();
            let mut unhealthy_streak: u32 = 0;

            // Watchdog attivo finché questa generation rimane proprietaria del backend.
            loop {
                if !self.sleep_interruptible(generation, WATCHDOG_POLL_INTERVAL) {
                    return;
                }

                if became_ready_at.elapsed() >= WATCHDOG_STABLE_UPTIME {
                    consecutive_failures = 0;
                }

                let exited_code = {
                    let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
                    if guard.generation != generation {
                        return;
                    }
                    match guard.child.as_mut() {
                        Some(child) => match child.try_wait() {
                            Ok(Some(status)) => Some(
                                status
                                    .code()
                                    .map(|c| c.to_string())
                                    .unwrap_or_else(|| "sconosciuto".to_string()),
                            ),
                            Ok(None) => None,
                            Err(_) => None,
                        },
                        None => Some("mancante".to_string()),
                    }
                };

                if let Some(code) = exited_code {
                    consecutive_failures = consecutive_failures.saturating_add(1);
                    let reason = format!(
                        "Il processo backend locale è terminato in modo imprevisto (codice {code})."
                    );
                    if !self.record_crash_and_should_restart(
                        generation,
                        consecutive_failures,
                        &reason,
                    ) {
                        return;
                    }
                    let backoff = compute_backoff(consecutive_failures);
                    if !self.sleep_interruptible(generation, backoff) {
                        return;
                    }
                    break;
                }

                // Verifica autenticata che il processo sulla porta appartenga esattamente a questa sessione.
                if probe_jarvis_health_authenticated(port, token.expose(), &instance_id) {
                    unhealthy_streak = 0;
                } else {
                    unhealthy_streak = unhealthy_streak.saturating_add(1);
                    if unhealthy_streak >= WATCHDOG_UNHEALTHY_THRESHOLD {
                        consecutive_failures = consecutive_failures.saturating_add(1);
                        let reason = format!(
                            "Il backend locale non risponde correttamente alle verifiche autenticate su porta {port}."
                        );
                        if !self.record_crash_and_should_restart(
                            generation,
                            consecutive_failures,
                            &reason,
                        ) {
                            return;
                        }
                        let backoff = compute_backoff(consecutive_failures);
                        if !self.sleep_interruptible(generation, backoff) {
                            return;
                        }
                        break;
                    }
                }
            }
        }
    }

    fn record_crash_and_should_restart(
        &self,
        generation: u64,
        _consecutive_failures: u32,
        reason: &str,
    ) -> bool {
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        if guard.generation != generation {
            return false;
        }
        stop_child_locked(&mut guard);
        guard.pid = None;
        guard.port = None;
        guard.url.clear();
        guard.managed = false;
        guard.instance_id = None;
        guard.session_token = None;

        let now = Instant::now();
        while let Some(&front) = guard.crash_timestamps.front() {
            if now.duration_since(front) > WATCHDOG_RESTART_WINDOW {
                guard.crash_timestamps.pop_front();
            } else {
                break;
            }
        }

        if guard.crash_timestamps.len() >= WATCHDOG_MAX_RESTARTS_IN_WINDOW {
            guard.state = BackendLifecycleState::Error;
            guard.error = Some(format!(
                "{reason} Limite di riavvio automatico raggiunto ({WATCHDOG_MAX_RESTARTS_IN_WINDOW} tentativi in {}s). Usa Riavvia backend per riprovare.",
                WATCHDOG_RESTART_WINDOW.as_secs()
            ));
            return false;
        }

        guard.crash_timestamps.push_back(now);
        guard.restart_count = guard.restart_count.saturating_add(1);
        guard.state = BackendLifecycleState::Restarting;
        guard.error = Some(format!("{reason} Riavvio controllato in corso..."));
        true
    }

    fn spawn_and_wait_ready(
        &self,
        app: &AppHandle,
        data_dir: &Path,
        generation: u64,
    ) -> Result<Option<(u16, SecretToken, String)>, String> {
        // 1. MAI collegarsi alla cieca a servizi già in ascolto su porta 8000.
        // Riserva sempre una porta loopback libera e avvia un processo posseduto da questa sessione.
        let port = pick_free_port(PREFERRED_PORT)?;
        let url = format!("http://127.0.0.1:{port}");
        let session_token = generate_session_token()?;
        let instance_id = generate_instance_id()?;

        // 2. Costruisci il comando di avvio passando il segreto esclusivamente via env var.
        let mut command = resolve_backend_command(app, data_dir, port, &session_token, &instance_id)?;

        // 3. Ruota i log senza mai cancellare quelli della sessione precedente.
        let log_path =
            storage::rotate_backend_log(data_dir, true, MAX_LOG_BYTES, MAX_LOG_ARCHIVES)
                .unwrap_or_else(|_| storage::backend_log_path(data_dir));
        if let Some(parent) = log_path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        if let Ok(log_file) = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&log_path)
        {
            if let Ok(err_file) = log_file.try_clone() {
                command.stdout(Stdio::from(log_file));
                command.stderr(Stdio::from(err_file));
            }
        } else {
            command.stdout(Stdio::null());
            command.stderr(Stdio::null());
        }
        command.stdin(Stdio::null());

        let child = command
            .spawn()
            .map_err(|err| format!("Impossibile avviare il processo backend Python: {err}"))?;

        let pid = child.id();

        #[cfg(windows)]
        let job = {
            let job = WindowsJobObject::new_kill_on_close();
            if let Some(ref j) = job {
                j.assign_child(&child);
            }
            job
        };

        {
            let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            if guard.generation != generation {
                let mut orphan = child;
                let _ = orphan.kill();
                let _ = orphan.wait();
                return Ok(None);
            }
            // Garanzia single-instance: chiude eventuale figlio precedente prima di registrare il nuovo.
            stop_child_locked(&mut guard);
            guard.port = Some(port);
            guard.url = url;
            guard.pid = Some(pid);
            guard.managed = true;
            guard.instance_id = Some(instance_id.clone());
            guard.session_token = Some(session_token.clone());
            guard.child = Some(child);
            #[cfg(windows)]
            {
                guard.job = job;
            }
        }

        // 4. Attendi /api/v1/health autenticato verificando esplicitamente l'identità di sessione.
        let deadline = Instant::now() + STARTUP_TIMEOUT;
        while Instant::now() < deadline {
            {
                let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
                if guard.generation != generation {
                    return Ok(None);
                }
                if let Some(ref mut child) = guard.child {
                    if let Ok(Some(status)) = child.try_wait() {
                        let code = status
                            .code()
                            .map(|c| c.to_string())
                            .unwrap_or_else(|| "sconosciuto".to_string());
                        return Err(format!(
                            "Il backend locale è terminato durante l’avvio (codice {code}). Log: {}",
                            log_path.display()
                        ));
                    }
                }
            }

            if probe_jarvis_health_authenticated(port, session_token.expose(), &instance_id) {
                let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
                if guard.generation != generation {
                    return Ok(None);
                }
                guard.state = BackendLifecycleState::Ready;
                guard.error = None;
                return Ok(Some((port, session_token, instance_id)));
            }

            thread::sleep(HEALTH_POLL_INTERVAL);
        }

        Err(format!(
            "Timeout durante l’attesa di /api/v1/health autenticato su porta {port}. Log: {}",
            log_path.display()
        ))
    }
}

impl Default for BackendManager {
    fn default() -> Self {
        Self::new()
    }
}

fn compute_backoff(attempt: u32) -> Duration {
    let exp = attempt.saturating_sub(1).min(5);
    let secs = WATCHDOG_BASE_BACKOFF_SECS
        .saturating_mul(1u64 << exp)
        .min(WATCHDOG_MAX_BACKOFF_SECS);
    Duration::from_secs(secs)
}

fn stop_child_locked(guard: &mut BackendInner) {
    if let Some(mut child) = guard.child.take() {
        let _ = child.kill();
        let _ = child.wait();
    }
    #[cfg(windows)]
    {
        guard.job = None;
    }
}

fn pick_free_port(preferred: u16) -> Result<u16, String> {
    if let Ok(listener) = TcpListener::bind(("127.0.0.1", preferred)) {
        drop(listener);
        return Ok(preferred);
    }
    let listener = TcpListener::bind(("127.0.0.1", 0))
        .map_err(|e| format!("Impossibile riservare una porta locale libera: {e}"))?;
    let port = listener
        .local_addr()
        .map_err(|e| format!("Impossibile leggere la porta assegnata: {e}"))?
        .port();
    drop(listener);
    Ok(port)
}

/// Verifica autenticata dell'appartenenza del backend alla sessione corrente.
/// Rifiuta qualsiasi servizio estraneo che non convalidi il token o non corrisponda a `expected_instance_id`.
fn probe_jarvis_health_authenticated(port: u16, session_token: &str, expected_instance_id: &str) -> bool {
    let url = format!("http://127.0.0.1:{port}/api/v1/health");
    let agent = ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_millis(800))
        .timeout_read(Duration::from_millis(4000))
        .build();
    let auth_header = format!("Bearer {session_token}");
    match agent.get(&url).set("Authorization", &auth_header).call() {
        Ok(resp) if resp.status() == 200 => {
            let header_match = resp
                .header("X-Jarvis-Instance-Id")
                .map(|v| v.trim() == expected_instance_id)
                .unwrap_or(false);
            if !header_match {
                return false;
            }
            resp.into_json::<serde_json::Value>()
                .map(|json| {
                    json.get("connected").and_then(|v| v.as_bool()) == Some(true)
                        && json.get("instance_id").and_then(|v| v.as_str())
                            == Some(expected_instance_id)
                })
                .unwrap_or(false)
        }
        _ => false,
    }
}

fn resolve_backend_command(
    app: &AppHandle,
    data_dir: &Path,
    port: u16,
    session_token: &SecretToken,
    instance_id: &str,
) -> Result<Command, String> {
    let ollama_url = resolve_ollama_endpoint();

    let mut candidate_exes: Vec<PathBuf> = Vec::new();
    if let Ok(resource_dir) = app.path().resource_dir() {
        candidate_exes.push(resource_dir.join("backend").join("jarvis-backend.exe"));
        candidate_exes.push(
            resource_dir
                .join("resources")
                .join("backend")
                .join("jarvis-backend.exe"),
        );
        candidate_exes.push(resource_dir.join("backend").join("jarvis-backend"));
    }

    if let Ok(cwd) = std::env::current_dir() {
        candidate_exes.push(
            cwd.join("backend")
                .join("dist")
                .join("jarvis-backend")
                .join("jarvis-backend.exe"),
        );
        candidate_exes.push(
            cwd.join("..")
                .join("backend")
                .join("dist")
                .join("jarvis-backend")
                .join("jarvis-backend.exe"),
        );
        candidate_exes.push(
            cwd.join("backend")
                .join("dist")
                .join("jarvis-backend")
                .join("jarvis-backend"),
        );
    }

    if let Some(exe) = candidate_exes.into_iter().find(|p| p.is_file()) {
        let mut cmd = Command::new(&exe);
        if let Some(dir) = exe.parent() {
            cmd.current_dir(dir);
        }
        apply_backend_env(&mut cmd, data_dir, port, &ollama_url, session_token, instance_id);
        apply_windows_flags(&mut cmd);
        return Ok(cmd);
    }

    // Fallback esclusivo per sviluppo locale con backend/.venv.
    if cfg!(debug_assertions) {
        if let Some(dev_backend_dir) = find_dev_backend_dir() {
            let python = find_dev_python(&dev_backend_dir);
            let mut cmd = Command::new(python);
            cmd.current_dir(&dev_backend_dir).args([
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                &port.to_string(),
            ]);
            apply_backend_env(&mut cmd, data_dir, port, &ollama_url, session_token, instance_id);
            apply_windows_flags(&mut cmd);
            return Ok(cmd);
        }
    }

    Err(
        "Eseguibile del backend JARVIS non trovato nel pacchetto dell’applicazione (atteso backend/jarvis-backend.exe)."
            .to_string(),
    )
}

fn find_dev_backend_dir() -> Option<PathBuf> {
    if let Ok(explicit) = std::env::var("JARVIS_BACKEND_DIR") {
        let p = PathBuf::from(explicit);
        if p.join("app").join("main.py").is_file() {
            return Some(p);
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        for rel in ["backend", "../backend"] {
            let p = cwd.join(rel);
            if p.join("app").join("main.py").is_file() {
                return Some(p);
            }
        }
    }
    None
}

fn find_dev_python(backend_dir: &Path) -> PathBuf {
    let win_venv = backend_dir.join(".venv").join("Scripts").join("python.exe");
    if win_venv.is_file() {
        return win_venv;
    }
    let unix_venv = backend_dir.join(".venv").join("bin").join("python");
    if unix_venv.is_file() {
        return unix_venv;
    }
    if cfg!(windows) {
        PathBuf::from("python")
    } else {
        PathBuf::from("python3")
    }
}

fn apply_backend_env(
    cmd: &mut Command,
    data_dir: &Path,
    port: u16,
    ollama_url: &str,
    session_token: &SecretToken,
    instance_id: &str,
) {
    let runtime_mode = if cfg!(debug_assertions) {
        "dev"
    } else {
        "release"
    };
    cmd.env("JARVIS_HOST", "127.0.0.1")
        .env("JARVIS_PORT", port.to_string())
        .env("JARVIS_CORS_ORIGINS", DESKTOP_CORS_ORIGINS)
        .env("JARVIS_DATA_DIR", data_dir)
        .env("JARVIS_OLLAMA_URL", ollama_url)
        .env("JARVIS_RUNTIME_MODE", runtime_mode)
        .env("JARVIS_AUTH_MODE", "required")
        .env("JARVIS_SESSION_TOKEN", session_token.expose())
        .env("JARVIS_INSTANCE_ID", instance_id)
        .env("PYTHONUNBUFFERED", "1");
}

#[cfg(windows)]
fn apply_windows_flags(cmd: &mut Command) {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    cmd.creation_flags(CREATE_NO_WINDOW);
}

#[cfg(not(windows))]
fn apply_windows_flags(_cmd: &mut Command) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn secret_token_is_redacted_in_debug() {
        let tok = SecretToken("super-secret-value-1234".to_string());
        let formatted = format!("{tok:?}");
        assert_eq!(formatted, "[REDACTED]");
        assert!(!formatted.contains("super-secret"));
    }

    #[test]
    fn backoff_is_exponential_and_capped() {
        assert_eq!(compute_backoff(1), Duration::from_secs(1));
        assert_eq!(compute_backoff(2), Duration::from_secs(2));
        assert_eq!(compute_backoff(3), Duration::from_secs(4));
        assert_eq!(compute_backoff(4), Duration::from_secs(8));
        assert_eq!(compute_backoff(5), Duration::from_secs(16));
        assert_eq!(compute_backoff(6), Duration::from_secs(30));
        assert_eq!(compute_backoff(20), Duration::from_secs(30));
    }

    #[test]
    fn session_token_has_256_bit_hex_length() {
        let t1 = generate_session_token().expect("token 1");
        let t2 = generate_session_token().expect("token 2");
        assert_eq!(t1.expose().len(), 64);
        assert_eq!(t2.expose().len(), 64);
        assert_ne!(t1.expose(), t2.expose());
    }
}
