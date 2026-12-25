use std::fs::{self, OpenOptions};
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

const DESKTOP_CORS_ORIGINS: &str = "http://tauri.localhost,https://tauri.localhost,http://localhost:3000,http://127.0.0.1:3000,http://localhost:8080,http://127.0.0.1:8080";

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

#[derive(Debug, Clone)]
pub struct BackendSnapshot {
    pub state: BackendLifecycleState,
    pub url: String,
    pub port: Option<u16>,
    pub pid: Option<u32>,
    pub managed: bool,
    pub error: Option<String>,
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
            error: guard.error.clone(),
        }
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
            guard.managed = false;
            guard.generation
        };

        let manager = self.clone();
        thread::spawn(move || {
            manager.run_startup(&app, &data_dir, generation);
        });
    }

    pub fn stop(&self) {
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        guard.generation = guard.generation.wrapping_add(1);
        stop_child_locked(&mut guard);
        guard.state = BackendLifecycleState::Stopped;
        guard.pid = None;
        guard.managed = false;
    }

    fn run_startup(&self, app: &AppHandle, data_dir: &Path, generation: u64) {
        // 1. Se un backend JARVIS è già in ascolto sulla porta preferita, collegati senza duplicare processi.
        if probe_jarvis_health(PREFERRED_PORT) {
            let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            if guard.generation != generation {
                return;
            }
            guard.port = Some(PREFERRED_PORT);
            guard.url = format!("http://127.0.0.1:{PREFERRED_PORT}");
            guard.pid = None;
            guard.managed = false;
            guard.state = BackendLifecycleState::Ready;
            guard.error = None;
            return;
        }

        // 2. Scegli una porta libera su loopback senza conflitti.
        let port = match pick_free_port(PREFERRED_PORT) {
            Ok(p) => p,
            Err(err) => {
                self.set_error(generation, err);
                return;
            }
        };
        let url = format!("http://127.0.0.1:{port}");

        // 3. Individua il binario PyInstaller --onedir (produzione) oppure l'ambiente dev.
        let launch_cmd = match resolve_backend_command(app, data_dir, port) {
            Ok(cmd) => cmd,
            Err(err) => {
                self.set_error(generation, err);
                return;
            }
        };

        let mut command = launch_cmd;
        let log_path = storage::backend_log_path(data_dir);
        if let Some(parent) = log_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        if let Ok(log_file) = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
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

        let child = match command.spawn() {
            Ok(c) => c,
            Err(err) => {
                self.set_error(
                    generation,
                    format!("Impossibile avviare il processo backend Python: {err}"),
                );
                return;
            }
        };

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
                // Una nuova richiesta di start/stop è intervenuta nel frattempo: termina subito questo figlio.
                let mut orphan = child;
                let _ = orphan.kill();
                let _ = orphan.wait();
                return;
            }
            guard.port = Some(port);
            guard.url = url.clone();
            guard.pid = Some(pid);
            guard.managed = true;
            guard.child = Some(child);
            #[cfg(windows)]
            {
                guard.job = job;
            }
        }

        // 4. Attendi /api/v1/health verificando anche eventuali uscite premature del processo.
        let deadline = Instant::now() + STARTUP_TIMEOUT;
        while Instant::now() < deadline {
            {
                let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
                if guard.generation != generation {
                    return;
                }
                if let Some(ref mut child) = guard.child {
                    match child.try_wait() {
                        Ok(Some(status)) => {
                            let code = status
                                .code()
                                .map(|c| c.to_string())
                                .unwrap_or_else(|| "sconosciuto".to_string());
                            guard.child = None;
                            guard.pid = None;
                            guard.managed = false;
                            guard.state = BackendLifecycleState::Error;
                            guard.error = Some(format!(
                                "Il backend locale è terminato durante l’avvio (codice {code}). Log: {}",
                                log_path.display()
                            ));
                            return;
                        }
                        Ok(None) => {}
                        Err(_) => {}
                    }
                }
            }

            if probe_jarvis_health(port) {
                let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
                if guard.generation != generation {
                    return;
                }
                guard.state = BackendLifecycleState::Ready;
                guard.error = None;
                return;
            }

            thread::sleep(HEALTH_POLL_INTERVAL);
        }

        self.set_error(
            generation,
            format!(
                "Timeout durante l’attesa di /api/v1/health su porta {port}. Controlla i log in {}",
                log_path.display()
            ),
        );
    }

    fn set_error(&self, generation: u64, message: String) {
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        if guard.generation != generation {
            return;
        }
        stop_child_locked(&mut guard);
        guard.state = BackendLifecycleState::Error;
        guard.pid = None;
        guard.managed = false;
        guard.error = Some(message);
    }
}

impl Default for BackendManager {
    fn default() -> Self {
        Self::new()
    }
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

fn probe_jarvis_health(port: u16) -> bool {
    let url = format!("http://127.0.0.1:{port}/api/v1/health");
    let agent = ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_millis(800))
        .timeout_read(Duration::from_millis(5000))
        .build();
    match agent.get(&url).call() {
        Ok(resp) if resp.status() == 200 => resp
            .into_json::<serde_json::Value>()
            .map(|json| json.get("connected").is_some() && json.get("message").is_some())
            .unwrap_or(false),
        _ => false,
    }
}

fn resolve_backend_command(app: &AppHandle, data_dir: &Path, port: u16) -> Result<Command, String> {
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
        apply_backend_env(&mut cmd, data_dir, port, &ollama_url);
        apply_windows_flags(&mut cmd);
        return Ok(cmd);
    }

    // Fallback esclusivo per sviluppo locale con backend/.venv.
    if cfg!(debug_assertions) {
        if let Some(dev_backend_dir) = find_dev_backend_dir() {
            let python = find_dev_python(&dev_backend_dir);
            let mut cmd = Command::new(python);
            cmd.current_dir(&dev_backend_dir)
                .args([
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    &port.to_string(),
                ]);
            apply_backend_env(&mut cmd, data_dir, port, &ollama_url);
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

fn apply_backend_env(cmd: &mut Command, data_dir: &Path, port: u16, ollama_url: &str) {
    cmd.env("JARVIS_HOST", "127.0.0.1")
        .env("JARVIS_PORT", port.to_string())
        .env("JARVIS_CORS_ORIGINS", DESKTOP_CORS_ORIGINS)
        .env("JARVIS_DATA_DIR", data_dir)
        .env("JARVIS_OLLAMA_URL", ollama_url)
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
