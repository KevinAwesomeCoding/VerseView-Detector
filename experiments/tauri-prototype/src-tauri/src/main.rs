#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod companion;

use companion::{CompanionManager, LaunchTrace};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex,
};
use tauri::{Manager, State, WindowEvent};

struct ExitState(AtomicBool);
struct TraceState(Arc<Mutex<LaunchTrace>>);

fn trace_event(trace: &TraceState, event: &str) {
    let _ = trace
        .0
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .record(event);
}

fn close_owned_backend(
    manager: Arc<Mutex<CompanionManager>>,
) -> Result<companion::BackendStatus, String> {
    let initial = manager
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .shutdown()?;
    if !initial.is_closing() {
        return Ok(initial);
    }
    loop {
        let status = manager.lock().unwrap_or_else(|e| e.into_inner()).status();
        if !status.is_closing() {
            return if status.is_stop_timeout() || status.is_failed() {
                Err(status.message().to_string())
            } else {
                Ok(status)
            };
        }
        std::thread::sleep(std::time::Duration::from_millis(50));
    }
}

#[tauri::command]
fn record_launch_trace(event: String, trace: State<'_, TraceState>) -> Result<(), String> {
    trace
        .0
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .record(&event)
}

#[tauri::command]
async fn backend_state(
    manager: State<'_, Arc<Mutex<CompanionManager>>>,
    trace: State<'_, TraceState>,
) -> Result<companion::BackendStatus, String> {
    trace_event(&trace, "backend_poll_handler_enter");
    let manager = Arc::clone(manager.inner());
    let trace = Arc::clone(&trace.0);
    tauri::async_runtime::spawn_blocking(move || {
        let mut manager = manager.lock().unwrap_or_else(|e| e.into_inner());
        let starting = manager.status().is_starting();
        if starting {
            let _ = trace
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .record("backend_poll_lock_acquired");
        }
        let status = manager.status();
        if starting {
            let _ = trace
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .record("backend_poll_status");
        }
        status
    })
    .await
    .map_err(|_| "Backend status check task did not complete.".to_string())
}

#[tauri::command]
async fn launch_backend(
    manager: State<'_, Arc<Mutex<CompanionManager>>>,
    trace: State<'_, TraceState>,
) -> Result<companion::BackendStatus, String> {
    trace_event(&trace, "launch_handler_enter");
    let manager = Arc::clone(manager.inner());
    let trace = Arc::clone(&trace.0);
    tauri::async_runtime::spawn_blocking(move || {
        let initial = {
            let mut manager = manager.lock().unwrap_or_else(|e| e.into_inner());
            let _ = trace
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .record("launch_lock_acquired");
            manager.launch(&trace)?
        };
        let _ = trace
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record("launch_lock_released");
        let launch_generation = initial.generation();
        if !initial.is_starting() {
            let _ = trace
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .record("launch_handler_return");
            return Ok(initial);
        }
        let _ = trace
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record("launch_poll_started");
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(21);
        loop {
            let status = manager.lock().unwrap_or_else(|e| e.into_inner()).status();
            if status.generation() != launch_generation {
                let _ = trace
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .record("launch_handler_return");
                return Err(
                    "This backend launch was cancelled or superseded; check current status.".into(),
                );
            }
            if !status.is_starting() {
                if status.is_ready() {
                    let _ = trace
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .record("launch_ready_received");
                    let _ = trace
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .record("launch_state_committed");
                } else if status.is_failed() {
                    let _ = trace.lock().unwrap_or_else(|e| e.into_inner()).record(
                        if status.is_start_timeout() {
                            "launch_ready_timeout"
                        } else {
                            "launch_ready_invalid"
                        },
                    );
                }
                let _ = trace
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .record("launch_handler_return");
                return if status.is_failed() {
                    Err(status.message().to_string())
                } else {
                    Ok(status)
                };
            }
            if std::time::Instant::now() >= deadline {
                let _ = trace
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .record("launch_ready_timeout");
                let mut manager = manager.lock().unwrap_or_else(|e| e.into_inner());
                manager.shutdown()?;
                let _ = trace
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .record("launch_handler_return");
                return Err(
                    "Python companion did not become ready before the startup deadline.".into(),
                );
            }
            std::thread::sleep(std::time::Duration::from_millis(25));
        }
    })
    .await
    .map_err(|_| "Backend launch task did not complete.".to_string())?
}

#[tauri::command]
async fn close_backend(
    manager: State<'_, Arc<Mutex<CompanionManager>>>,
) -> Result<companion::BackendStatus, String> {
    let manager = Arc::clone(manager.inner());
    tauri::async_runtime::spawn_blocking(move || close_owned_backend(manager))
        .await
        .map_err(|_| "Backend shutdown task did not complete.".to_string())?
}

#[tauri::command]
async fn observer_snapshot(
    manager: State<'_, Arc<Mutex<CompanionManager>>>,
) -> Result<Option<serde_json::Value>, String> {
    let manager = Arc::clone(manager.inner());
    tauri::async_runtime::spawn_blocking(move || {
        manager
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .observer_snapshot()
    })
    .await
    .map_err(|_| "Observer snapshot task did not complete.".to_string())?
}

#[tauri::command]
async fn submit_engine_action(
    manager: State<'_, Arc<Mutex<CompanionManager>>>,
    session_id: String,
    control_id: String,
    action: String,
    payload: serde_json::Value,
) -> Result<String, String> {
    let manager = Arc::clone(manager.inner());
    tauri::async_runtime::spawn_blocking(move || {
        manager.lock().unwrap_or_else(|e| e.into_inner()).submit(
            &session_id,
            &control_id,
            &action,
            payload,
        )
    })
    .await
    .map_err(|_| "Engine action staging task did not complete.".to_string())?
}

fn main() {
    tauri::Builder::default()
        .manage(Arc::new(Mutex::new(CompanionManager::default())))
        .manage(TraceState(Arc::new(Mutex::new(LaunchTrace::default()))))
        .manage(ExitState(AtomicBool::new(false)))
        .invoke_handler(tauri::generate_handler![
            record_launch_trace,
            backend_state,
            launch_backend,
            close_backend,
            observer_snapshot,
            submit_engine_action
        ])
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let app = window.app_handle().clone();
                let exit = app.state::<ExitState>();
                if exit.0.swap(true, Ordering::AcqRel) {
                    return;
                }
                std::thread::spawn(move || {
                    let result = app.state::<Arc<Mutex<CompanionManager>>>().inner().clone();
                    let result = close_owned_backend(result);
                    if result.is_ok() {
                        app.exit(0);
                    } else {
                        app.state::<ExitState>().0.store(false, Ordering::Release);
                    }
                });
            }
        })
        .run(tauri::generate_context!())
        .expect("could not start the isolated Tauri UI experiment");
}
