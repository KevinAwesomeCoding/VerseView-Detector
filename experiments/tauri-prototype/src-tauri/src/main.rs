#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod companion;

use companion::CompanionManager;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Mutex,
};
use tauri::{Manager, State, WindowEvent};

struct ExitState(AtomicBool);

#[tauri::command]
fn backend_state(manager: State<'_, Mutex<CompanionManager>>) -> companion::BackendStatus {
    manager.lock().unwrap_or_else(|e| e.into_inner()).status()
}

#[tauri::command]
fn launch_backend(
    manager: State<'_, Mutex<CompanionManager>>,
) -> Result<companion::BackendStatus, String> {
    manager.lock().unwrap_or_else(|e| e.into_inner()).launch()
}

#[tauri::command]
fn close_backend(
    manager: State<'_, Mutex<CompanionManager>>,
) -> Result<companion::BackendStatus, String> {
    manager.lock().unwrap_or_else(|e| e.into_inner()).shutdown()
}

#[tauri::command]
fn observer_snapshot(
    manager: State<'_, Mutex<CompanionManager>>,
) -> Result<Option<serde_json::Value>, String> {
    manager
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .observer_snapshot()
}

#[tauri::command]
fn submit_engine_action(
    manager: State<'_, Mutex<CompanionManager>>,
    session_id: String,
    control_id: String,
    action: String,
    payload: serde_json::Value,
) -> Result<String, String> {
    manager.lock().unwrap_or_else(|e| e.into_inner()).submit(
        &session_id,
        &control_id,
        &action,
        payload,
    )
}

fn main() {
    tauri::Builder::default()
        .manage(Mutex::new(CompanionManager::default()))
        .manage(ExitState(AtomicBool::new(false)))
        .invoke_handler(tauri::generate_handler![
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
                    let result = app
                        .state::<Mutex<CompanionManager>>()
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .shutdown();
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
