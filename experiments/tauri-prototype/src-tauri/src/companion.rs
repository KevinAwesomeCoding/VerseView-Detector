use serde::Serialize;
use serde_json::Value;
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const READY_TIMEOUT: Duration = Duration::from_secs(20);
const SHUTDOWN_TIMEOUT: Duration = Duration::from_secs(30);
const ALLOWED_ACTIONS: [&str; 3] = ["start", "stop", "panic"];

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BackendStatus {
    status: String,
    message: String,
    pid: Option<u32>,
    owned: bool,
    verification: bool,
}

impl BackendStatus {
    fn new(status: &str, message: &str, pid: Option<u32>, owned: bool) -> Self {
        Self {
            status: status.into(),
            message: message.into(),
            pid,
            owned,
            verification: true,
        }
    }
}

struct ChildProcess {
    child: Child,
    stdin: Option<ChildStdin>,
}

pub struct CompanionManager {
    process: Option<ChildProcess>,
    status: BackendStatus,
    profile: PathBuf,
    python: Option<PathBuf>,
    repository: Option<PathBuf>,
    enabled: bool,
}

impl Default for CompanionManager {
    fn default() -> Self {
        let enabled = std::env::var("VV_PHASE10_ENABLE_QA_COMPANION").as_deref() == Ok("1");
        let python = std::env::var_os("VV_PHASE10_PYTHON").map(PathBuf::from);
        let repository = std::env::var_os("VV_PHASE10_REPO_ROOT").map(PathBuf::from);
        let status = if enabled && python.is_some() && repository.is_some() {
            BackendStatus::new(
                "available",
                "Verification-only Python companion is configured; it will use a temporary QA profile.",
                None,
                false,
            )
        } else {
            BackendStatus::new(
                "unavailable",
                "Python companion is disabled. Enable the explicit Phase 10 QA environment to use the isolated fake backend.",
                None,
                false,
            )
        };
        Self {
            process: None,
            status,
            profile: std::env::temp_dir()
                .join("VerseView-Tauri-Phase10")
                .join("QA")
                .join("Backend"),
            python,
            repository,
            enabled,
        }
    }
}

impl CompanionManager {
    pub fn status(&mut self) -> BackendStatus {
        if let Some(process) = self.process.as_mut() {
            match process.child.try_wait() {
                Ok(Some(_)) => {
                    self.process = None;
                    self.status = BackendStatus::new(
                        "failed",
                        "Verification backend exited. It was not restarted automatically.",
                        None,
                        false,
                    );
                }
                Err(_) => {
                    self.status = BackendStatus::new(
                        "failed",
                        "Verification backend status could not be checked.",
                        None,
                        true,
                    );
                }
                Ok(None) => {}
            }
        }
        self.status.clone()
    }

    pub fn launch(&mut self) -> Result<BackendStatus, String> {
        if self.process.is_some() {
            return Ok(self.status());
        }
        if !self.enabled {
            return Err("Enable the explicit Phase 10 QA companion environment first.".into());
        }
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
        fs::create_dir_all(&self.profile)
            .map_err(|_| "Isolated QA profile could not be created.")?;
        if !self
            .profile
            .components()
            .any(|part| part.as_os_str() == "QA")
        {
            return Err("Verification profile must remain under QA.".into());
        }
        self.status = BackendStatus::new(
            "starting",
            "Starting the verification-only Python companion; recognition remains stopped.",
            None,
            false,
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
        for key in ["PYTHONHOME", "PYTHONPATH", "VV_RUN_BOT"] {
            command.env_remove(key);
        }
        let mut child = command
            .spawn()
            .map_err(|_| "Python verification backend could not start.")?;
        let pid = child.id();
        let stdin = child.stdin.take();
        let stdout = child
            .stdout
            .take()
            .ok_or("Backend stdout was unavailable.")?;
        let (send, receive) = mpsc::sync_channel(1);
        thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            let mut line = String::new();
            let first = reader.read_line(&mut line).map(|_| line.clone());
            let _ = send.send(first);
            loop {
                line.clear();
                match reader.read_line(&mut line) {
                    Ok(0) | Err(_) => break,
                    Ok(_) => {}
                }
            }
        });
        let ready = match receive.recv_timeout(READY_TIMEOUT) {
            Ok(Ok(line)) => serde_json::from_str::<Value>(&line).ok(),
            _ => None,
        };
        let valid = ready.as_ref().is_some_and(|value| {
            value.get("ready") == Some(&Value::Bool(true))
                && value.get("verification") == Some(&Value::Bool(true))
                && value.get("guiImported") == Some(&Value::Bool(false))
                && value.get("pid").and_then(Value::as_u64) == Some(pid as u64)
                && value.get("frozen").and_then(Value::as_bool).is_some()
        });
        if !valid {
            let _ = child.kill();
            let _ = child.wait();
            self.status = BackendStatus::new(
                "failed",
                "Python companion did not return the expected isolated readiness protocol.",
                None,
                false,
            );
            return Err(self.status.message.clone());
        }
        self.process = Some(ChildProcess { child, stdin });
        self.status = BackendStatus::new(
            "ready",
            "Verification backend ready · fake devices/providers · no live services.",
            Some(pid),
            true,
        );
        Ok(self.status.clone())
    }

    pub fn shutdown(&mut self) -> Result<BackendStatus, String> {
        let Some(process) = self.process.as_mut() else {
            self.status = BackendStatus::new(
                "available",
                "Backend is stopped. Recognition is stopped.",
                None,
                false,
            );
            return Ok(self.status.clone());
        };
        self.status = BackendStatus::new(
            "closing",
            "Stopping and closing the owned verification backend.",
            Some(process.child.id()),
            true,
        );
        if let Some(mut stdin) = process.stdin.take() {
            stdin
                .write_all(b"{\"action\":\"shutdown\"}\n")
                .map_err(|_| "Shutdown request could not be written to the backend.")?;
            stdin
                .flush()
                .map_err(|_| "Shutdown request could not be flushed.")?;
        }
        let deadline = std::time::Instant::now() + SHUTDOWN_TIMEOUT;
        loop {
            if let Some(process) = self.process.as_mut() {
                match process.child.try_wait() {
                    Ok(Some(status)) if status.success() => {
                        self.process = None;
                        self.status = BackendStatus::new(
                            "available",
                            "Backend closed cleanly. Recognition is stopped.",
                            None,
                            false,
                        );
                        return Ok(self.status.clone());
                    }
                    Ok(Some(_)) => {
                        self.process = None;
                        self.status = BackendStatus::new(
                            "failed",
                            "Backend exited during shutdown. Inspect its private log.",
                            None,
                            false,
                        );
                        return Err(self.status.message.clone());
                    }
                    Err(_) => {
                        self.status = BackendStatus::new(
                            "failed",
                            "Backend is still owned but shutdown status could not be read.",
                            Some(process.child.id()),
                            true,
                        );
                        return Err(self.status.message.clone());
                    }
                    Ok(None) => {}
                }
            }
            if std::time::Instant::now() >= deadline {
                let pid = self.process.as_ref().map(|p| p.child.id());
                self.status = BackendStatus::new(
                    "stop_timeout",
                    "Backend is still stopping. Keep the app open and retry cleanup.",
                    pid,
                    true,
                );
                return Err(self.status.message.clone());
            }
            thread::sleep(Duration::from_millis(50));
        }
    }

    pub fn observer_snapshot(&mut self) -> Result<Option<Value>, String> {
        let Some(pid) = self.status.pid else {
            return Ok(None);
        };
        let path = self
            .profile
            .join("Observer")
            .join(format!("engine-{pid}.json"));
        let metadata =
            fs::symlink_metadata(&path).map_err(|_| "Observer snapshot is not ready.")?;
        if metadata.file_type().is_symlink() || !metadata.is_file() {
            return Err("Observer snapshot path is invalid.".into());
        }
        if SystemTime::now()
            .duration_since(metadata.modified().unwrap_or(UNIX_EPOCH))
            .unwrap_or(Duration::MAX)
            > Duration::from_secs(6)
        {
            return Err("Observer snapshot is stale; no command was sent.".into());
        }
        let bytes = fs::read(path).map_err(|_| "Observer snapshot could not be read.")?;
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
    ) -> Result<String, String> {
        if !ALLOWED_ACTIONS.contains(&action) || !valid_id(session_id) || !valid_id(control_id) {
            return Err("Invalid session, control, or action.".into());
        }
        let snapshot = self
            .observer_snapshot()?
            .ok_or("Verification backend is not ready.")?;
        if !authorized_action(&snapshot, session_id, control_id, action) {
            return Err("Session changed or action is no longer authorized.".into());
        }
        let pid = self.status.pid.ok_or("Backend is not owned.")?;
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
        let packet = serde_json::json!({
            "id": id,
            "control_id": control_id,
            "session_id": session_id,
            "action": action,
            "created_at": SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64()
        });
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

fn authorized_action(snapshot: &Value, session_id: &str, control_id: &str, action: &str) -> bool {
    ALLOWED_ACTIONS.contains(&action)
        && snapshot.get("session_id").and_then(Value::as_str) == Some(session_id)
        && snapshot.pointer("/control/id").and_then(Value::as_str) == Some(control_id)
        && snapshot
            .pointer("/control/actions")
            .and_then(Value::as_array)
            .is_some_and(|actions| actions.iter().any(|value| value.as_str() == Some(action)))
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

    #[test]
    fn identifiers_and_command_allowlist_are_strict() {
        assert!(valid_id("0123456789abcdef0123456789abcdef"));
        assert!(!valid_id("0123456789ABCDEF0123456789ABCDEF"));
        assert!(!valid_id("../outside"));
        assert!(ALLOWED_ACTIONS.contains(&"start"));
        assert!(!ALLOWED_ACTIONS.contains(&"send_reference"));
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
}
