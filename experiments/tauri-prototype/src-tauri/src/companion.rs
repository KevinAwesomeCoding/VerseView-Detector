use serde::Serialize;
use serde_json::Value;
use std::collections::HashSet;
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const READY_TIMEOUT: Duration = Duration::from_secs(20);
const SHUTDOWN_TIMEOUT: Duration = Duration::from_secs(30);
const CHILD_TERMINATION_TIMEOUT: Duration = Duration::from_secs(2);
const DENIED_ENV: [&str; 23] = [
    "VV_RUN_BOT",
    "VV_MANAGED_BOT",
    "VV_BOT_TOKEN",
    "VV_GUILD_ID",
    "VV_BRIDGE_TOKEN",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_API_KEY",
    "DEEPGRAM_API_KEY",
    "SARVAM_API_KEY",
    "SARVAM_API_KEY_BACKUP",
    "ASSEMBLYAI_API_KEY",
    "GLADIA_API_KEY",
    "AZURE_SPEECH_KEY",
    "GROQ_API_KEY",
    "CEREBRAS_API_KEY",
    "MISTRAL_API_KEY",
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENAI_API_KEY",
    "ONWARDS_FREEPI_API_KEY",
    "FREEPI_API_KEY",
    "CLOUDFLARE_API_TOKEN",
    "CLOUDFLARE_ACCOUNT_ID",
];
const ALLOWED_ACTIONS: [&str; 24] = [
    "start",
    "stop",
    "panic",
    "new_session",
    "resume_saved",
    "list_sessions",
    "preview_session",
    "save_session",
    "emergency_save",
    "set_worship",
    "set_ask_before_sending",
    "save_settings",
    "retry_stream",
    "set_context",
    "verse_preview",
    "chapter_browse",
    "send_reference",
    "generate_notes",
    "cancel_notes",
    "edit_outline",
    "clear_history",
    "grid_preview",
    "restore_session",
    "discard_session",
];

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BackendStatus {
    status: String,
    message: String,
    pid: Option<u32>,
    owned: bool,
    verification: bool,
    launch_generation: u64,
}

impl BackendStatus {
    fn new(
        status: &str,
        message: &str,
        pid: Option<u32>,
        owned: bool,
        launch_generation: u64,
    ) -> Self {
        Self {
            status: status.into(),
            message: message.into(),
            pid,
            owned,
            verification: true,
            launch_generation,
        }
    }

    pub fn is_starting(&self) -> bool {
        self.status == "starting"
    }

    pub fn is_ready(&self) -> bool {
        self.status == "ready"
    }

    pub fn is_failed(&self) -> bool {
        self.status == "failed" || self.status == "start_timeout" || self.status == "cleanup_failed"
    }

    pub fn is_start_timeout(&self) -> bool {
        self.status == "start_timeout"
    }

    pub fn is_cleanup_failed(&self) -> bool {
        self.status == "cleanup_failed"
    }

    pub fn is_closing(&self) -> bool {
        self.status == "closing"
    }

    pub fn is_available(&self) -> bool {
        self.status == "available"
    }

    pub fn message(&self) -> &str {
        &self.message
    }

    pub fn generation(&self) -> u64 {
        self.launch_generation
    }
}

struct ChildProcess {
    child: Child,
    stdin: Option<ChildStdin>,
    ready: Option<Receiver<Result<String, ()>>>,
    ready_deadline: Option<Instant>,
    shutdown_deadline: Option<Instant>,
}

pub struct CompanionManager {
    process: Option<ChildProcess>,
    status: BackendStatus,
    profile: PathBuf,
    python: Option<PathBuf>,
    repository: Option<PathBuf>,
    enabled: bool,
    launch_generation: u64,
    launch_blocked: bool,
}

pub struct LaunchTrace {
    path: PathBuf,
    started: Instant,
    periodic_seen: HashSet<String>,
}

fn terminate_child_bounded(child: &mut Child) -> Result<bool, ()> {
    if child.try_wait().map_err(|_| ())?.is_some() {
        return Ok(true);
    }
    if child.kill().is_err() && child.try_wait().map_err(|_| ())?.is_none() {
        return Err(());
    }
    let deadline = Instant::now() + CHILD_TERMINATION_TIMEOUT;
    loop {
        if child.try_wait().map_err(|_| ())?.is_some() {
            return Ok(true);
        }
        if Instant::now() >= deadline {
            return Ok(false);
        }
        thread::sleep(Duration::from_millis(20));
    }
}

impl Default for LaunchTrace {
    fn default() -> Self {
        let profile_name = std::env::var("VV_PHASE11_PROFILE_NAME")
            .ok()
            .filter(|value| valid_profile_name(value))
            .unwrap_or_else(|| format!("trace-{}", std::process::id()));
        Self {
            path: std::env::temp_dir()
                .join("VerseView-Tauri-Phase11")
                .join("QA")
                .join(profile_name)
                .join("Logs")
                .join("tauri-launch.jsonl"),
            started: Instant::now(),
            periodic_seen: HashSet::new(),
        }
    }
}

impl LaunchTrace {
    pub fn record(&mut self, event: &str) -> Result<(), String> {
        const ALLOWED: [&str; 46] = [
            "renderer_launch_click",
            "renderer_invoke_begin",
            "renderer_invoke_resolve",
            "renderer_invoke_reject",
            "renderer_refresh_begin",
            "renderer_refresh_resolve",
            "renderer_refresh_reject",
            "launch_handler_enter",
            "launch_lock_acquired",
            "launch_lock_released",
            "launch_poll_started",
            "launch_spawn_begin",
            "launch_child_spawned",
            "launch_stdout_reader_started",
            "launch_ready_received",
            "launch_ready_timeout",
            "launch_ready_invalid",
            "launch_cleanup_failed",
            "launch_state_committed",
            "launch_handler_return",
            "backend_poll_handler_enter",
            "backend_poll_lock_acquired",
            "backend_poll_status",
            "renderer_status_ready",
            "renderer_status_nonready",
            "operator_start_transaction",
            "operator_new_session_pending",
            "operator_new_session_submitted",
            "operator_sync_reconnecting",
            "operator_sync_correlated_new_session",
            "operator_sync_correlated_start",
            "operator_sync_pending_transition",
            "operator_sync_invalid_connection",
            "operator_sync_invalid_reconnect",
            "operator_sync_invalid_owner",
            "operator_sync_invalid_session",
            "operator_sync_unverified_reconnect",
            "operator_sync_unavailable",
            "operator_sync_other_connection",
            "observer_backend_status_failed",
            "observer_backend_unavailable",
            "observer_snapshot_missing_same_child",
            "observer_snapshot_missing_other_child",
            "observer_snapshot_read_failed",
            "observer_snapshot_identity_mismatch",
            "observer_snapshot_valid",
        ];
        if !ALLOWED.contains(&event) {
            return Err("Launch trace event is not allowed.".into());
        }
        if event == "renderer_launch_click" {
            self.periodic_seen.clear();
        }
        const PERIODIC: [&str; 8] = [
            "backend_poll_handler_enter",
            "backend_poll_lock_acquired",
            "backend_poll_status",
            "observer_backend_unavailable",
            "observer_snapshot_valid",
            "observer_snapshot_missing_same_child",
            "observer_snapshot_read_failed",
            "operator_sync_reconnecting",
        ];
        if PERIODIC.contains(&event) && !self.periodic_seen.insert(event.to_owned()) {
            return Ok(());
        }
        if let Some(parent) = self.path.parent() {
            fs::create_dir_all(parent).map_err(|_| "Launch trace folder is unavailable.")?;
        }
        let row = serde_json::json!({
            "elapsed_ms": self.started.elapsed().as_millis(),
            "event": event,
        });
        let mut file = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.path)
            .map_err(|_| "Launch trace file is unavailable.")?;
        serde_json::to_writer(&mut file, &row).map_err(|_| "Launch trace could not be encoded.")?;
        file.write_all(b"\n")
            .map_err(|_| "Launch trace could not be written.".to_string())
    }
}

impl Default for CompanionManager {
    fn default() -> Self {
        let enabled = std::env::var("VV_PHASE11_ENABLE_QA_COMPANION").as_deref() == Ok("1");
        let python = std::env::var_os("VV_PHASE11_PYTHON").map(PathBuf::from);
        let repository = std::env::var_os("VV_PHASE11_REPO_ROOT").map(PathBuf::from);
        let profile_name = std::env::var("VV_PHASE11_PROFILE_NAME")
            .ok()
            .filter(|value| valid_profile_name(value))
            .unwrap_or_else(|| {
                let nonce = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .unwrap_or_default()
                    .as_micros();
                format!("Backend-{}-{nonce}", std::process::id())
            });
        let status = if enabled && python.is_some() && repository.is_some() {
            BackendStatus::new(
                "available",
                "Verification-only Python companion is configured; it will use a temporary QA profile.",
                None,
                false,
                0,
            )
        } else {
            BackendStatus::new(
                "unavailable",
                "Python companion is disabled. Enable the explicit Phase 10 QA environment to use the isolated fake backend.",
                None,
                false,
                0,
            )
        };
        Self {
            process: None,
            status,
            profile: std::env::temp_dir()
                .join("VerseView-Tauri-Phase11")
                .join("QA")
                .join(profile_name),
            python,
            repository,
            enabled,
            launch_generation: 0,
            launch_blocked: false,
        }
    }
}

impl CompanionManager {
    pub fn status(&mut self) -> BackendStatus {
        if self.status.is_starting() {
            let readiness = self
                .process
                .as_ref()
                .and_then(|process| process.ready.as_ref().map(|receiver| receiver.try_recv()));
            match readiness {
                Some(Ok(Ok(line))) => {
                    let pid = self.process.as_ref().map(|process| process.child.id());
                    let ready = serde_json::from_str::<Value>(&line).ok();
                    let valid = ready.as_ref().is_some_and(|value| {
                        value.get("ready") == Some(&Value::Bool(true))
                            && value.get("verification") == Some(&Value::Bool(true))
                            && value.get("guiImported") == Some(&Value::Bool(false))
                            && value.get("pid").and_then(Value::as_u64) == pid.map(u64::from)
                            && value.get("frozen").and_then(Value::as_bool).is_some()
                    });
                    if valid {
                        if let Some(process) = self.process.as_mut() {
                            process.ready = None;
                            process.ready_deadline = None;
                        }
                        self.status = BackendStatus::new(
                            "ready",
                            "Verification backend ready · fake devices/providers · no live services.",
                            pid,
                            true,
                            self.launch_generation,
                        );
                    } else {
                        self.fail_startup("Python companion did not return the expected isolated readiness protocol.");
                    }
                }
                Some(Ok(Err(()))) | Some(Err(TryRecvError::Disconnected)) => {
                    self.fail_startup("Python companion exited before readiness.");
                }
                Some(Err(TryRecvError::Empty)) => {
                    let expired = self
                        .process
                        .as_ref()
                        .and_then(|process| process.ready_deadline)
                        .is_some_and(|deadline| Instant::now() >= deadline);
                    let exited = self
                        .process
                        .as_mut()
                        .and_then(|process| process.child.try_wait().ok().flatten())
                        .is_some();
                    if expired || exited {
                        let message = if expired {
                            "Python companion did not become ready before the startup deadline."
                        } else {
                            "Python companion exited before readiness."
                        };
                        self.fail_startup(message);
                        if expired && self.status.status == "failed" {
                            self.status.status = "start_timeout".into();
                        }
                    }
                }
                None => {}
            }
        }
        if let Some(process) = self.process.as_mut() {
            match process.child.try_wait() {
                Ok(Some(exit)) => {
                    let stopping = self.status.is_closing();
                    self.process = None;
                    self.status = BackendStatus::new(
                        if stopping && exit.success() {
                            "available"
                        } else {
                            "failed"
                        },
                        if stopping && exit.success() {
                            "Backend closed cleanly. Recognition is stopped."
                        } else if stopping {
                            "Backend exited during shutdown. Inspect its private log."
                        } else {
                            "Verification backend exited. It was not restarted automatically."
                        },
                        None,
                        false,
                        self.launch_generation,
                    );
                }
                Err(_) => {
                    self.status = BackendStatus::new(
                        "failed",
                        "Verification backend status could not be checked.",
                        None,
                        true,
                        self.launch_generation,
                    );
                }
                Ok(None) => {
                    if self.status.is_closing()
                        && process
                            .shutdown_deadline
                            .is_some_and(|deadline| Instant::now() >= deadline)
                    {
                        self.status = BackendStatus::new(
                            "stop_timeout",
                            "Backend is still owned but shutdown timed out. Keep the app open and retry cleanup.",
                            Some(process.child.id()),
                            true,
                            self.launch_generation,
                        );
                    }
                }
            }
        }
        self.status.clone()
    }

    fn fail_startup(&mut self, message: &str) {
        let mut cleanup_error = None;
        if let Some(process) = self.process.as_mut() {
            match terminate_child_bounded(&mut process.child) {
                Ok(true) => self.process = None,
                Ok(false) => {
                    cleanup_error = Some("Python child did not exit before the cleanup deadline.")
                }
                Err(()) => {
                    cleanup_error =
                        Some("Python child termination could not be confirmed; retry cleanup.")
                }
            }
        }
        if let Some(error) = cleanup_error {
            self.launch_blocked = true;
            let pid = self.process.as_ref().map(|process| process.child.id());
            self.status =
                BackendStatus::new("cleanup_failed", error, pid, true, self.launch_generation);
        } else {
            self.status =
                BackendStatus::new("failed", message, None, false, self.launch_generation);
        }
    }

    pub fn launch(&mut self, trace: &Arc<Mutex<LaunchTrace>>) -> Result<BackendStatus, String> {
        let _ = trace
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record("launch_spawn_begin");
        if self.launch_blocked {
            return Err("Backend launch is blocked while the owned child is shutting down.".into());
        }
        if self.process.is_some() {
            return Ok(self.status());
        }
        if !self.enabled {
            return Err("Enable the explicit Phase 11 QA companion environment first.".into());
        }
        self.launch_generation = self.launch_generation.saturating_add(1).max(1);
        let launch_generation = self.launch_generation;
        let python = self
            .python
            .as_ref()
            .ok_or("Python executable is not configured")?;
        let repository = self
            .repository
            .as_ref()
            .ok_or("Repository source is not configured")?;
        let script = repository.join("desktop_backend.py");
        if !script.is_file() {
            return Err("Python desktop backend source was not found.".into());
        }
        let qa_root = std::env::temp_dir()
            .join("VerseView-Tauri-Phase11")
            .join("QA");
        fs::create_dir_all(&qa_root).map_err(|_| "Isolated QA profile could not be created.")?;
        let qa_root = fs::canonicalize(&qa_root)
            .map_err(|_| "Isolated QA directory could not be verified.")?;
        let profile_name = self
            .profile
            .file_name()
            .and_then(|value| value.to_str())
            .filter(|value| valid_profile_name(value))
            .ok_or("Verification profile name is invalid.")?;
        let profile = qa_root.join(profile_name);
        if let Ok(metadata) = fs::symlink_metadata(&profile) {
            if metadata.file_type().is_symlink() || !metadata.is_dir() {
                return Err("Verification profile path is invalid.".into());
            }
        } else {
            fs::create_dir(&profile).map_err(|_| "Isolated QA profile could not be created.")?;
        }
        let profile = fs::canonicalize(&profile)
            .map_err(|_| "Verification profile could not be verified.")?;
        if profile.parent() != Some(qa_root.as_path()) {
            return Err("Verification profile escaped the isolated QA directory.".into());
        }
        self.profile = profile;
        self.status = BackendStatus::new(
            "starting",
            "Starting the verification-only Python companion; recognition remains stopped.",
            None,
            false,
            launch_generation,
        );
        let mut command = Command::new(python);
        command
            .current_dir(repository)
            .arg(script)
            .arg("--profile")
            .arg(&self.profile)
            .arg("--verify-isolated")
            .env("VV_PREVIEW_TEST_PROFILE", "1")
            .env("VERSEVIEW_PROFILE_DIRECTORY", &self.profile)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x0800_0000);
        }
        for key in ["PYTHONHOME", "PYTHONPATH"] {
            command.env_remove(key);
        }
        for key in DENIED_ENV {
            command.env_remove(key);
        }
        let mut child = match command.spawn() {
            Ok(value) => value,
            Err(_) => {
                self.status = BackendStatus::new(
                    "failed",
                    "Python verification backend could not start.",
                    None,
                    false,
                    launch_generation,
                );
                return Err(self.status.message.clone());
            }
        };
        let pid = child.id();
        let _ = trace
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record("launch_child_spawned");
        let stdin = child.stdin.take();
        let Some(stdout) = child.stdout.take() else {
            let _ = child.kill();
            let _ = child.wait();
            self.status = BackendStatus::new(
                "failed",
                "Backend stdout was unavailable.",
                None,
                false,
                launch_generation,
            );
            return Err(self.status.message.clone());
        };
        let (send, receive) = mpsc::sync_channel(1);
        thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            let mut line = String::new();
            let first = reader
                .read_line(&mut line)
                .map(|_| line.clone())
                .map_err(|_| ());
            let _ = send.send(first);
            loop {
                line.clear();
                match reader.read_line(&mut line) {
                    Ok(0) | Err(_) => break,
                    Ok(_) => {}
                }
            }
        });
        let _ = trace
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record("launch_stdout_reader_started");
        self.process = Some(ChildProcess {
            child,
            stdin,
            ready: Some(receive),
            ready_deadline: Some(Instant::now() + READY_TIMEOUT),
            shutdown_deadline: None,
        });
        self.status = BackendStatus::new(
            "starting",
            "Starting the verification-only Python companion; recognition remains stopped.",
            Some(pid),
            true,
            launch_generation,
        );
        Ok(self.status.clone())
    }

    pub fn shutdown(&mut self) -> Result<BackendStatus, String> {
        if self.status.is_starting() {
            let cleanup = self
                .process
                .as_mut()
                .map(|process| terminate_child_bounded(&mut process.child));
            if self.process.is_some() && !matches!(cleanup, Some(Ok(true))) {
                let pid = self.process.as_ref().map(|process| process.child.id());
                self.launch_blocked = true;
                self.status = BackendStatus::new(
                    "cleanup_failed",
                    "Pending backend termination could not be confirmed; retry cleanup.",
                    pid,
                    true,
                    self.launch_generation,
                );
                return Err(self.status.message.clone());
            }
            self.process = None;
            self.launch_generation = self.launch_generation.saturating_add(1);
            self.launch_blocked = true;
            self.status = BackendStatus::new(
                "available",
                "Backend launch cancelled. Recognition remains stopped.",
                None,
                false,
                self.launch_generation,
            );
            return Ok(self.status.clone());
        }
        let Some(process) = self.process.as_mut() else {
            self.launch_blocked = true;
            self.status = BackendStatus::new(
                "available",
                "Backend is stopped. Recognition is stopped.",
                None,
                false,
                self.launch_generation,
            );
            return Ok(self.status.clone());
        };
        if self.status.is_closing() {
            return Ok(self.status.clone());
        }
        self.launch_blocked = true;
        self.status = BackendStatus::new(
            "closing",
            "Stopping and closing the owned verification backend.",
            Some(process.child.id()),
            true,
            self.launch_generation,
        );
        if let Some(mut stdin) = process.stdin.take() {
            let sent = stdin
                .write_all(b"{\"action\":\"shutdown\"}\n")
                .and_then(|()| stdin.flush());
            if sent.is_err() {
                self.status = BackendStatus::new(
                    "failed",
                    "Shutdown request could not be sent; backend ownership is retained.",
                    Some(process.child.id()),
                    true,
                    self.launch_generation,
                );
                return Err(self.status.message.clone());
            }
        }
        process.shutdown_deadline = Some(Instant::now() + SHUTDOWN_TIMEOUT);
        Ok(self.status.clone())
    }

    pub fn finish_close(&mut self, generation: u64) -> Result<BackendStatus, String> {
        if self.launch_generation != generation
            || self.process.is_some()
            || !self.status.is_available()
        {
            return Err(
                "Backend close could not confirm the same generation fully stopped.".into(),
            );
        }
        self.launch_blocked = false;
        Ok(self.status.clone())
    }
    pub fn observer_snapshot(&mut self) -> Result<Option<Value>, String> {
        let Some(pid) = self.status.pid else {
            return Ok(None);
        };
        let path = self
            .profile
            .join("Observer")
            .join(format!("engine-{pid}.json"));
        let metadata = match fs::symlink_metadata(&path) {
            Ok(value) => value,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(_) => return Err("Observer snapshot could not be inspected.".into()),
        };
        if metadata.file_type().is_symlink() || !metadata.is_file() {
            return Err("Observer snapshot path is invalid.".into());
        }
        if SystemTime::now()
            .duration_since(metadata.modified().unwrap_or(UNIX_EPOCH))
            .unwrap_or(Duration::MAX)
            > Duration::from_secs(6)
        {
            return Ok(None);
        }
        let bytes = match fs::read(path) {
            Ok(value) => value,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(_) => return Err("Observer snapshot could not be read.".into()),
        };
        if bytes.len() > 2 * 1024 * 1024 {
            return Err("Observer snapshot exceeded its size limit.".into());
        }
        let snapshot: Value =
            serde_json::from_slice(&bytes).map_err(|_| "Observer snapshot was invalid JSON.")?;
        if snapshot.get("pid").and_then(Value::as_u64) != Some(pid as u64)
            || snapshot.get("host").and_then(|v| v.get("verification")) != Some(&Value::Bool(true))
        {
            return Err("Observer snapshot did not match the owned verification process.".into());
        }
        Ok(Some(snapshot))
    }

    pub fn submit(
        &mut self,
        session_id: &str,
        control_id: &str,
        action: &str,
        payload: Value,
    ) -> Result<String, String> {
        let ready = self.status();
        if ready.status != "ready" || !ready.owned {
            return Err("Verification backend is not currently ready; no command was sent.".into());
        }
        if !valid_id(session_id) || !valid_id(control_id) {
            return Err("Invalid session, control, or action.".into());
        }
        if !payload_valid(action, &payload) {
            return Err(
                "This action or its fields are unavailable in the isolated QA companion.".into(),
            );
        }
        let snapshot = self
            .observer_snapshot()?
            .ok_or("Verification backend is not ready.")?;
        if !authorized_action(&snapshot, session_id, control_id, action) {
            return Err("Session changed or action is no longer authorized.".into());
        }
        let pid = self.status.pid.ok_or("Backend is not owned.")?;
        let current = self.status();
        if current.status != "ready" || !current.owned || current.pid != Some(pid) {
            return Err("Verification backend changed before the command was staged.".into());
        }
        let directory = self
            .profile
            .join("Observer")
            .join(format!("control-{pid}-{control_id}"));
        let metadata =
            fs::symlink_metadata(&directory).map_err(|_| "Command inbox is unavailable.")?;
        if metadata.file_type().is_symlink() || !metadata.is_dir() {
            return Err("Command inbox path is invalid.".into());
        }
        let id = command_id(pid);
        let mut packet = serde_json::json!({
            "id": id,
            "control_id": control_id,
            "session_id": session_id,
            "action": action,
            "created_at": SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64()
        });
        if let (Some(fields), Some(values)) = (packet.as_object_mut(), payload.as_object()) {
            fields.extend(
                values
                    .iter()
                    .map(|(key, value)| (key.clone(), value.clone())),
            );
        }
        let temporary = directory.join(format!(".command-{id}.tmp"));
        let target = directory.join(format!("command-{id}.json"));
        let data = serde_json::to_vec(&packet).map_err(|_| "Command could not be encoded.")?;
        let mut file = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&temporary)
            .map_err(|_| "Command could not be staged.")?;
        file.write_all(&data)
            .map_err(|_| "Command could not be written.")?;
        file.sync_all()
            .map_err(|_| "Command could not be flushed.")?;
        fs::rename(&temporary, &target).map_err(|_| {
            let _ = fs::remove_file(&temporary);
            "Command could not be committed atomically."
        })?;
        Ok(id)
    }
}

fn valid_id(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

fn valid_profile_name(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 64
        && value.as_bytes()[0].is_ascii_alphanumeric()
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-' || byte == b'_')
}

fn authorized_action(snapshot: &Value, session_id: &str, control_id: &str, action: &str) -> bool {
    ALLOWED_ACTIONS.contains(&action)
        && snapshot.get("session_id").and_then(Value::as_str) == Some(session_id)
        && snapshot.pointer("/control/id").and_then(Value::as_str) == Some(control_id)
        && snapshot
            .pointer("/control/actions")
            .and_then(Value::as_array)
            .is_some_and(|actions| actions.iter().any(|value| value.as_str() == Some(action)))
}

fn has_only_fields(payload: &Value, allowed: &[&str], required: &[&str]) -> bool {
    let Some(fields) = payload.as_object() else {
        return false;
    };
    fields.keys().all(|key| allowed.contains(&key.as_str()))
        && required.iter().all(|key| fields.contains_key(*key))
}

fn payload_valid(action: &str, payload: &Value) -> bool {
    if !ALLOWED_ACTIONS.contains(&action) || payload.to_string().len() > 16_384 {
        return false;
    }
    match action {
        "start" | "stop" | "panic" | "new_session" | "save_session" | "emergency_save"
        | "cancel_notes" => has_only_fields(payload, &[], &[]),
        "list_sessions" => {
            has_only_fields(payload, &["page"], &["page"])
                && payload["page"].as_u64().is_some_and(|page| page <= 499)
        }
        "preview_session" => {
            has_only_fields(payload, &["record_id", "page"], &["record_id", "page"])
                && payload["record_id"].as_str().is_some_and(valid_id)
                && payload["page"]
                    .as_u64()
                    .is_some_and(|page| page <= 8_388_608)
        }
        "resume_saved" => {
            has_only_fields(
                payload,
                &["record_id", "record_revision"],
                &["record_id", "record_revision"],
            ) && payload["record_id"].as_str().is_some_and(valid_id)
                && payload["record_revision"].as_str().is_some_and(valid_id)
        }
        "restore_session" | "discard_session" => {
            has_only_fields(payload, &["recovery_revision"], &["recovery_revision"])
                && payload["recovery_revision"].as_str().is_some_and(valid_id)
        }
        "set_worship" | "set_ask_before_sending" => {
            has_only_fields(payload, &["enabled"], &["enabled"]) && payload["enabled"].is_boolean()
        }
        "save_settings" => {
            const SAFE_SETTINGS: [&str; 18] = [
                "language",
                "stt_engine",
                "stt_model",
                "dual_stt_enabled",
                "secondary_language",
                "secondary_stt_engine",
                "secondary_stt_model",
                "mic_device_key",
                "bible_translation",
                "confidence",
                "manual_confirm",
                "verify",
                "verse_interrupt",
                "spoken_numeral_mode",
                "smart_amen",
                "auto_clear_verse",
                "auto_clear_verse_seconds",
                "auto_save_notes",
            ];
            has_only_fields(
                payload,
                &["settings_revision", "changes"],
                &["settings_revision", "changes"],
            ) && payload["settings_revision"].as_str().is_some_and(valid_id)
                && payload["changes"].as_object().is_some_and(|changes| {
                    !changes.is_empty()
                        && changes.len() <= SAFE_SETTINGS.len()
                        && changes
                            .keys()
                            .all(|key| SAFE_SETTINGS.contains(&key.as_str()))
                })
        }
        "retry_stream" => {
            has_only_fields(payload, &["role"], &["role"])
                && matches!(payload["role"].as_str(), Some("primary" | "secondary"))
        }
        "set_context" | "grid_preview" => {
            has_only_fields(
                payload,
                &["reference", "context_revision"],
                &["reference", "context_revision"],
            ) && payload["reference"].as_str().is_some_and(|value| {
                !value.trim().is_empty() && value.len() <= 128 && !value.contains('\0')
            }) && payload["context_revision"].as_str().is_some_and(valid_id)
        }
        "verse_preview" => {
            has_only_fields(payload, &["reference"], &["reference"])
                && payload["reference"].as_str().is_some_and(|value| {
                    !value.trim().is_empty() && value.len() <= 128 && !value.contains('\0')
                })
        }
        "chapter_browse" => {
            has_only_fields(payload, &["reference", "page"], &["reference", "page"])
                && payload["reference"].as_str().is_some_and(|value| {
                    !value.trim().is_empty() && value.len() <= 128 && !value.contains('\0')
                })
                && payload["page"].as_u64().is_some_and(|page| page <= 24)
        }
        "send_reference" => {
            has_only_fields(payload, &["selection_id"], &["selection_id"])
                && payload["selection_id"].as_str().is_some_and(valid_id)
        }
        "generate_notes" => {
            has_only_fields(payload, &["revision"], &["revision"])
                && payload["revision"].as_str().is_some_and(valid_id)
        }
        "edit_outline" => {
            has_only_fields(
                payload,
                &["outline_revision", "outline_text"],
                &["outline_revision", "outline_text"],
            ) && payload["outline_revision"].as_str().is_some_and(valid_id)
                && payload["outline_text"]
                    .as_str()
                    .is_some_and(|text| text.len() <= 4000 && !text.contains('\0'))
        }
        "clear_history" => {
            has_only_fields(payload, &["history_revision"], &["history_revision"])
                && payload["history_revision"].as_str().is_some_and(valid_id)
        }
        _ => false,
    }
}

fn command_id(pid: u32) -> String {
    static COUNTER: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    let time = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    format!(
        "{:016x}{:08x}{:08x}",
        time as u64,
        COUNTER.fetch_add(1, std::sync::atomic::Ordering::Relaxed) as u32,
        pid
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(windows)]
    fn stub_child() -> Child {
        let mut command = Command::new("powershell.exe");
        command
            .args([
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Start-Sleep -Seconds 30",
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000);
        command.spawn().expect("QA stub child should start")
    }

    #[cfg(windows)]
    fn manager_with_stub(
        ready_deadline: Instant,
    ) -> (CompanionManager, u32, mpsc::SyncSender<Result<String, ()>>) {
        let mut child = stub_child();
        let pid = child.id();
        let stdin = child.stdin.take();
        drop(child.stdout.take());
        let (sender, receiver) = mpsc::sync_channel(1);
        let mut manager = CompanionManager::default();
        manager.launch_generation = 4;
        manager.process = Some(ChildProcess {
            child,
            stdin,
            ready: Some(receiver),
            ready_deadline: Some(ready_deadline),
            shutdown_deadline: None,
        });
        manager.status =
            BackendStatus::new("starting", "Synthetic stub launch.", Some(pid), true, 4);
        (manager, pid, sender)
    }

    #[test]
    fn identifiers_and_command_allowlist_are_strict() {
        assert!(valid_id("0123456789abcdef0123456789abcdef"));
        assert!(!valid_id("0123456789ABCDEF0123456789ABCDEF"));
        assert!(!valid_id("../outside"));
        assert!(ALLOWED_ACTIONS.contains(&"start"));
        assert!(ALLOWED_ACTIONS.contains(&"send_reference"));
        assert!(!ALLOWED_ACTIONS.contains(&"start_bot"));
        assert!(DENIED_ENV.contains(&"VV_BOT_TOKEN"));
        assert!(DENIED_ENV.contains(&"GOOGLE_APPLICATION_CREDENTIALS"));
        assert!(DENIED_ENV.contains(&"GROQ_API_KEY"));
        assert!(valid_profile_name("qa-run_42"));
        assert!(!valid_profile_name("../outside"));
        assert!(!valid_profile_name(""));
    }

    #[test]
    fn actions_require_current_session_control_and_allowlist() {
        let snapshot = serde_json::json!({
            "session_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "control": {
                "id": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                "actions": ["start", "stop"]
            }
        });
        assert!(authorized_action(
            &snapshot,
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            "start"
        ));
        assert!(!authorized_action(
            &snapshot,
            "cccccccccccccccccccccccccccccccc",
            "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            "start"
        ));
        assert!(!authorized_action(
            &snapshot,
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "cccccccccccccccccccccccccccccccc",
            "start"
        ));
        assert!(!authorized_action(
            &snapshot,
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            "restart"
        ));
    }

    #[test]
    fn command_ids_are_unique_within_the_process() {
        let first = command_id(7);
        let second = command_id(7);
        assert_eq!(first.len(), 32);
        assert_ne!(first, second);
    }

    #[test]
    fn pending_launch_status_is_pollable_and_close_invalidates_its_generation() {
        let mut manager = CompanionManager::default();
        manager.launch_generation = 8;
        manager.status =
            BackendStatus::new("starting", "Synthetic pending launch.", None, false, 8);
        let before = Instant::now();
        assert!(manager.status().is_starting());
        assert!(before.elapsed() < Duration::from_millis(100));

        let closed = manager
            .shutdown()
            .expect("pending launch cancellation should succeed");
        assert!(!closed.is_starting());
        assert_eq!(closed.generation(), 9);
    }

    #[cfg(windows)]
    #[test]
    fn delayed_stub_ready_does_not_hold_status_lock_and_duplicate_launch_reuses_child() {
        let (mut manager, pid, sender) = manager_with_stub(Instant::now() + READY_TIMEOUT);
        let trace = Arc::new(Mutex::new(LaunchTrace::default()));
        let before = Instant::now();
        assert!(manager.status().is_starting());
        assert!(before.elapsed() < Duration::from_millis(100));
        let duplicate = manager
            .launch(&trace)
            .expect("existing launch should be reused");
        assert!(duplicate.is_starting());
        assert_eq!(duplicate.pid, Some(pid));
        assert_eq!(duplicate.generation(), 4);

        thread::sleep(Duration::from_millis(75));
        sender
            .send(Ok(format!(
                "{{\"ready\":true,\"verification\":true,\"guiImported\":false,\"pid\":{pid},\"frozen\":false}}\n"
            )))
            .expect("delayed synthetic ready should be queued");
        let ready = manager.status();
        assert!(ready.is_ready());
        assert_eq!(ready.pid, Some(pid));
        if let Some(mut process) = manager.process.take() {
            let _ = process.child.kill();
            let _ = process.child.wait();
        }
    }

    #[cfg(windows)]
    #[test]
    fn absent_ready_times_out_and_cleans_up_the_owned_child() {
        let (mut manager, pid, sender) =
            manager_with_stub(Instant::now() + Duration::from_millis(50));
        thread::sleep(Duration::from_millis(60));
        let failed = manager.status();
        assert!(failed.is_start_timeout());
        assert!(
            manager.process.is_none(),
            "timed out child is killed and reaped"
        );
        assert!(sender
            .send(Ok(format!(
                "{{\"ready\":true,\"verification\":true,\"guiImported\":false,\"pid\":{pid},\"frozen\":false}}\n"
            )))
            .is_err(), "expired receiver rejects a late ready message");
        assert!(
            manager.status().is_start_timeout(),
            "late ready cannot revive a timed-out generation"
        );
    }

    #[cfg(windows)]
    #[test]
    fn close_during_launch_cancels_and_reaps_the_stub_child() {
        let (mut manager, _, _sender) = manager_with_stub(Instant::now() + READY_TIMEOUT);
        let cancelled = manager
            .shutdown()
            .expect("startup cancellation should succeed");
        assert_eq!(cancelled.generation(), 5);
        assert!(!cancelled.is_starting());
        assert!(
            manager.process.is_none(),
            "cancelled child is killed and reaped"
        );
        assert!(
            manager.launch_blocked,
            "the close transaction gates a racing launch"
        );
        let trace = Arc::new(Mutex::new(LaunchTrace::default()));
        let blocked = manager
            .launch(&trace)
            .err()
            .expect("launch must not race pending close");
        assert!(blocked.contains("shutting down"));
        manager
            .finish_close(cancelled.generation())
            .expect("close should release its gate");
        assert!(!manager.launch_blocked);
    }

    #[test]
    fn stale_close_generation_cannot_release_a_new_launch_gate() {
        let mut manager = CompanionManager::default();
        manager.launch_generation = 12;
        manager.launch_blocked = true;
        manager.status =
            BackendStatus::new("available", "Synthetic backend stopped.", None, false, 12);
        manager
            .finish_close(12)
            .expect("the original close can finish with no owned child");

        // Simulate a subsequent launch after close. A delayed completion from
        // the earlier close must not clear a later generation's close gate.
        manager.launch_generation = 13;
        manager.launch_blocked = true;
        manager.status = BackendStatus::new(
            "available",
            "Synthetic replacement is stopping.",
            None,
            false,
            13,
        );
        assert!(manager.finish_close(12).is_err());
        assert!(manager.launch_blocked);
        assert_eq!(manager.status.generation(), 13);
    }

    #[cfg(windows)]
    #[test]
    fn child_exit_before_ready_is_reported_and_reaped() {
        let (mut manager, _, _sender) = manager_with_stub(Instant::now() + READY_TIMEOUT);
        if let Some(process) = manager.process.as_mut() {
            process
                .child
                .kill()
                .expect("QA stub child should be terminable");
        }
        thread::sleep(Duration::from_millis(25));
        let failed = manager.status();
        assert!(failed.is_failed());
        assert!(manager.process.is_none(), "exited child handle is reaped");
    }

    #[test]
    fn command_payloads_are_typed_bounded_and_credential_free() {
        let revision = "a".repeat(32);
        assert!(payload_valid("new_session", &serde_json::json!({})));
        assert!(payload_valid(
            "set_worship",
            &serde_json::json!({"enabled":true})
        ));
        assert!(payload_valid(
            "save_settings",
            &serde_json::json!({
                "settings_revision":revision,
                "changes":{"dual_stt_enabled":true,"secondary_language":"ml"}
            })
        ));
        assert!(payload_valid(
            "save_settings",
            &serde_json::json!({
                "settings_revision":revision,
                "changes":{"language":"en","stt_engine":"deepgram","mic_device_key":"0123456789abcdef0123456789abcdef"}
            })
        ));
        assert!(payload_valid(
            "save_settings",
            &serde_json::json!({
                "settings_revision":revision,
                "changes":{"dual_stt_enabled":true,"secondary_language":"ml","secondary_stt_engine":"sarvam","mic_device_key":"0123456789abcdef0123456789abcdef"}
            })
        ));
        assert!(!payload_valid(
            "save_settings",
            &serde_json::json!({
                "settings_revision":revision,
                "changes":{"groq_api_key":"never"}
            })
        ));
        assert!(!payload_valid(
            "save_settings",
            &serde_json::json!({
                "settings_revision":revision,
                "changes":{"cloud_settings":{"groq_api_key":"never"}}
            })
        ));
        assert!(!payload_valid(
            "save_settings",
            &serde_json::json!({
                "settings_revision":revision,
                "changes":{"mic_index":0}
            })
        ));
        assert!(payload_valid(
            "save_settings",
            &serde_json::json!({
                "settings_revision":revision,
                "changes":{"mic_device_key":"0123456789abcdef0123456789abcdef"}
            })
        ));
        assert!(!payload_valid(
            "save_settings",
            &serde_json::json!({
                "settings_revision":revision,
                "changes":{"remote_url":"https://example.invalid"}
            })
        ));
        assert!(!payload_valid(
            "save_settings",
            &serde_json::json!({
                "settings_revision":revision,
                "changes":{"watcher_enabled":true}
            })
        ));
        assert!(!payload_valid(
            "save_settings",
            &serde_json::json!({
                "settings_revision":revision,
                "changes":{}
            })
        ));
        assert!(!payload_valid(
            "save_settings",
            &serde_json::json!({
                "settings_revision":revision,
                "changes":{"confidence":"x".repeat(17_000)}
            })
        ));
        assert!(!payload_valid(
            "edit_outline",
            &serde_json::json!({
                "outline_revision":revision,"outline_text":"x".repeat(4001)
            })
        ));
        assert!(!payload_valid(
            "new_session",
            &serde_json::json!({"path":"C:/private"})
        ));
    }
}
