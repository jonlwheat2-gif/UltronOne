use rand::{rngs::OsRng, RngCore};
use serde::Serialize;
use std::collections::VecDeque;
use std::io::BufRead;
use std::net::TcpListener;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager};

const DEV_PORT: u16 = 8765;
const STARTUP_ATTEMPTS: usize = 180;
const LOG_CAPACITY: usize = 200;

pub struct RuntimeState {
    token: String,
    port: u16,
    child: Mutex<Option<Child>>,
    logs: Mutex<VecDeque<String>>,
    startup_lock: tokio::sync::Mutex<()>,
    pub ready: AtomicBool,
    pub shortcut_ready: AtomicBool,
    pub tray_ready: AtomicBool,
    stopping: AtomicBool,
}

impl RuntimeState {
    fn new(token: String, port: u16) -> Self {
        Self {
            token,
            port,
            child: Mutex::new(None),
            logs: Mutex::new(VecDeque::with_capacity(LOG_CAPACITY)),
            startup_lock: tokio::sync::Mutex::new(()),
            ready: AtomicBool::new(false),
            shortcut_ready: AtomicBool::new(false),
            tray_ready: AtomicBool::new(false),
            stopping: AtomicBool::new(false),
        }
    }

    fn push_log(&self, line: String) {
        let Ok(mut logs) = self.logs.lock() else {
            return;
        };
        if logs.len() == LOG_CAPACITY {
            logs.pop_front();
        }
        logs.push_back(line.chars().take(4_000).collect());
    }

    fn log_tail(&self, limit: usize) -> Vec<String> {
        self.logs
            .lock()
            .map(|logs| logs.iter().rev().take(limit).cloned().collect::<Vec<_>>())
            .unwrap_or_default()
    }

    fn api_base(&self) -> String {
        format!("http://127.0.0.1:{}", self.port)
    }
}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RuntimeConfig {
    pub api_base: String,
    pub api_token: String,
    pub port: u16,
    pub mode: &'static str,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RuntimeStatus {
    pub ready: bool,
    pub port: u16,
    pub pid: Option<u32>,
    pub mode: &'static str,
    pub shortcut_ready: bool,
    pub tray_ready: bool,
}

pub fn create_state() -> Result<Arc<RuntimeState>, String> {
    // Development uses the separately launched, trusted local server. Packaged
    // launches receive a fresh random bearer token on every run.
    let token = if cfg!(dev) {
        String::new()
    } else {
        let mut bytes = [0_u8; 32];
        OsRng.fill_bytes(&mut bytes);
        hex::encode(bytes)
    };
    let port = if cfg!(dev) {
        DEV_PORT
    } else {
        let listener = TcpListener::bind(("127.0.0.1", 0))
            .map_err(|error| format!("Could not reserve a loopback port: {error}"))?;
        let port = listener
            .local_addr()
            .map_err(|error| format!("Could not inspect the loopback port: {error}"))?
            .port();
        drop(listener);
        port
    };
    Ok(Arc::new(RuntimeState::new(token, port)))
}

fn sidecar_path(app: &AppHandle) -> Result<PathBuf, String> {
    let resource_dir = app
        .path()
        .resource_dir()
        .map_err(|error| format!("Could not locate bundled resources: {error}"))?;
    let executable = if cfg!(windows) {
        "ultron-runtime.exe"
    } else {
        "ultron-runtime"
    };
    let path = resource_dir.join(executable);
    if !path.is_file() {
        return Err(format!(
            "The bundled Python runtime is missing at {}. Rebuild with npm run tauri:build on the target OS.",
            path.display()
        ));
    }
    Ok(path)
}

fn spawn_log_reader<R>(reader: R, runtime: Arc<RuntimeState>, stream: &'static str)
where
    R: std::io::Read + Send + 'static,
{
    std::thread::spawn(move || {
        let mut reader = std::io::BufReader::new(reader);
        let mut bytes = Vec::new();
        loop {
            bytes.clear();
            match reader.read_until(b'\n', &mut bytes) {
                Ok(0) => break,
                Ok(_) => {
                    let line = String::from_utf8_lossy(&bytes);
                    let line = line.trim();
                    if !line.is_empty() {
                        runtime.push_log(format!("[{stream}] {line}"));
                    }
                }
                Err(error) => {
                    runtime.push_log(format!("[{stream}] log reader stopped: {error}"));
                    break;
                }
            }
        }
    });
}

pub fn start_sidecar(app: &AppHandle, runtime: Arc<RuntimeState>) -> Result<(), String> {
    if cfg!(dev) {
        runtime.push_log("[shell] Using the development runtime on port 8765".into());
        return Ok(());
    }
    if runtime.stopping.load(Ordering::SeqCst) {
        return Err("The runtime is shutting down.".into());
    }

    let executable = sidecar_path(app)?;
    let data_root = app
        .path()
        .app_data_dir()
        .map_err(|error| format!("Could not locate per-user app data: {error}"))?;
    let data_dir = data_root.join("data");
    let workspace_dir = data_root.join("workspace");
    let logs_dir = data_root.join("logs");
    for directory in [&data_root, &data_dir, &workspace_dir, &logs_dir] {
        std::fs::create_dir_all(directory).map_err(|error| {
            format!("Could not create per-user directory {}: {error}", directory.display())
        })?;
    }

    let port = runtime.port.to_string();
    let mut command = Command::new(&executable);
    command
        .args(["--host", "127.0.0.1", "--port", port.as_str()])
        .current_dir(&data_root)
        .env("ULTRON_HOST", "127.0.0.1")
        .env("ULTRON_PORT", &port)
        .env("ULTRON_API_TOKEN", &runtime.token)
        .env("ULTRON_NATIVE_SHELL", "1")
        .env("ULTRON_DATA_DIR", &data_dir)
        .env("ULTRON_WORKSPACE_DIR", &workspace_dir)
        .env(
            "ULTRON_CORS_ORIGINS",
            "http://tauri.localhost,https://tauri.localhost,http://localhost:5173,http://127.0.0.1:5173",
        )
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    runtime.push_log(format!("[shell] Starting {}", executable.display()));
    let mut child = command.spawn().map_err(|error| {
        format!("Could not start the bundled Python runtime {}: {error}", executable.display())
    })?;
    if let Some(stdout) = child.stdout.take() {
        spawn_log_reader(stdout, runtime.clone(), "runtime");
    }
    if let Some(stderr) = child.stderr.take() {
        spawn_log_reader(stderr, runtime.clone(), "error");
    }
    let pid = child.id();
    *runtime
        .child
        .lock()
        .map_err(|_| "Runtime process state is unavailable".to_string())? = Some(child);
    runtime.push_log(format!("[shell] Runtime process started with PID {pid}"));
    Ok(())
}

fn kill_child(runtime: &RuntimeState) {
    runtime.ready.store(false, Ordering::SeqCst);
    let child = runtime
        .child
        .lock()
        .map(|mut guard| guard.take())
        .unwrap_or(None);
    if let Some(mut child) = child {
        let _ = child.kill();
        let _ = child.wait();
    }
}

pub fn stop_sidecar(runtime: &RuntimeState) {
    runtime.stopping.store(true, Ordering::SeqCst);
    kill_child(runtime);
}

pub fn stop_from_app(app: &AppHandle) {
    let runtime = app.state::<Arc<RuntimeState>>();
    stop_sidecar(runtime.inner());
}

fn child_exit(runtime: &RuntimeState) -> Option<String> {
    let mut guard = runtime.child.lock().ok()?;
    let child = guard.as_mut()?;
    match child.try_wait() {
        Ok(Some(status)) => Some(format!("Runtime process exited with {status}")),
        Ok(None) => None,
        Err(error) => Some(format!("Could not inspect runtime process: {error}")),
    }
}

async fn wait_until_ready(app: &AppHandle, runtime: Arc<RuntimeState>) -> Result<(), String> {
    let _startup_guard = runtime.startup_lock.lock().await;
    if runtime.ready.load(Ordering::SeqCst) {
        return Ok(());
    }
    if runtime.stopping.load(Ordering::SeqCst) {
        return Err("Runtime startup was cancelled by application shutdown.".into());
    }
    let has_child = runtime
        .child
        .lock()
        .map(|guard| guard.is_some())
        .unwrap_or(false);
    if !cfg!(dev) && !has_child {
        start_sidecar(app, runtime.clone())?;
    }

    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(2))
        .build()
        .map_err(|error| format!("Could not create the runtime health client: {error}"))?;
    let url = format!("{}/api/health", runtime.api_base());
    let mut last_error = "Runtime has not answered yet".to_string();

    for _ in 0..STARTUP_ATTEMPTS {
        if runtime.stopping.load(Ordering::SeqCst) {
            return Err("Runtime startup was cancelled by application shutdown.".into());
        }
        if let Some(error) = child_exit(&runtime) {
            kill_child(&runtime);
            let logs = runtime.log_tail(8).into_iter().rev().collect::<Vec<_>>().join("\n");
            return Err(if logs.is_empty() {
                error
            } else {
                format!("{error}\n\nRecent runtime output:\n{logs}")
            });
        }

        let mut request = client.get(&url);
        if !runtime.token.is_empty() {
            request = request.bearer_auth(&runtime.token);
        }
        match request.send().await {
            Ok(response) if response.status().is_success() => {
                match response.json::<serde_json::Value>().await {
                    Ok(body)
                        if body.get("product").and_then(|value| value.as_str()) == Some("ULTRON ONE")
                            && body.get("status").and_then(|value| value.as_str()) == Some("ok") =>
                    {
                        runtime.ready.store(true, Ordering::SeqCst);
                        let _ = app.emit("ultron://runtime-ready", runtime.port);
                        runtime.push_log("[shell] Runtime health check passed".into());
                        return Ok(());
                    }
                    Ok(_) => {
                        kill_child(&runtime);
                        return Err(format!(
                            "Port {} is occupied by a different HTTP service. Stop that service and relaunch ULTRON ONE.",
                            runtime.port
                        ));
                    }
                    Err(error) => last_error = format!("Runtime health response was invalid: {error}"),
                }
            }
            Ok(response) => last_error = format!("Runtime health returned HTTP {}", response.status()),
            Err(error) => last_error = error.to_string(),
        }
        tokio::time::sleep(Duration::from_millis(250)).await;
    }

    kill_child(&runtime);
    let logs = runtime.log_tail(8).into_iter().rev().collect::<Vec<_>>().join("\n");
    Err(if logs.is_empty() {
        format!("Runtime did not become ready within 45 seconds: {last_error}")
    } else {
        format!("Runtime did not become ready within 45 seconds: {last_error}\n\nRecent runtime output:\n{logs}")
    })
}

#[tauri::command]
pub async fn runtime_config(
    app: AppHandle,
    state: tauri::State<'_, Arc<RuntimeState>>,
) -> Result<RuntimeConfig, String> {
    let runtime = state.inner().clone();
    wait_until_ready(&app, runtime.clone()).await?;
    Ok(RuntimeConfig {
        api_base: runtime.api_base(),
        api_token: runtime.token.clone(),
        port: runtime.port,
        mode: if cfg!(dev) { "development" } else { "packaged" },
    })
}

#[tauri::command]
pub fn runtime_status(state: tauri::State<'_, Arc<RuntimeState>>) -> RuntimeStatus {
    let runtime = state.inner();
    let exited = child_exit(runtime).is_some();
    if exited {
        kill_child(runtime);
    }
    let pid = runtime
        .child
        .lock()
        .ok()
        .and_then(|guard| guard.as_ref().map(Child::id));
    RuntimeStatus {
        ready: runtime.ready.load(Ordering::SeqCst) && !exited,
        port: runtime.port,
        pid,
        mode: if cfg!(dev) { "development" } else { "packaged" },
        shortcut_ready: runtime.shortcut_ready.load(Ordering::SeqCst),
        tray_ready: runtime.tray_ready.load(Ordering::SeqCst),
    }
}

#[tauri::command]
pub fn native_logs(state: tauri::State<'_, Arc<RuntimeState>>, limit: Option<usize>) -> Vec<String> {
    state.log_tail(limit.unwrap_or(80).clamp(1, 200))
}
