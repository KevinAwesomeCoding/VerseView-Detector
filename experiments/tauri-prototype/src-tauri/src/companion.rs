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
                .join("VerseView-Tauri-Phase11")
                .join("QA")
                .join(profile_name),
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
            return Err("Enable the explicit Phase 11 QA companion environment first.".into());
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
        for key in ["PYTHONHOME", "PYTHONPATH"] {
            command.env_remove(key);
        }
        for key in DENIED_ENV {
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
