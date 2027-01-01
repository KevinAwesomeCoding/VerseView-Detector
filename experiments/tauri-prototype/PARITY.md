# Phase 10 UI and companion parity checklist

Baseline: `origin/main` `e72f7c4a66ada063f63289ffbf214da6615a8e7a` (VerseView Detector v0.20.17).
The Tauri host loads the existing `desktop-preview/src/index.html` and its existing
renderer scripts/styles directly. Vite only resolves those assets, injects the
isolated fixture adapter before `desktop.js`, and optionally sets the renderer's
initial view for screenshot review; it does not fork dashboard business logic. The
adapter defaults to deterministic in-memory fixtures. With an explicit Phase 10
QA environment, it can launch the existing Python backend in verification-only
mode and wrap its observer snapshot for the shared renderer.

| UI surface | Existing source and contract | Phase 9 fixture behavior | Result |
| --- | --- | --- | --- |
| Dashboard shell and navigation | `desktop-preview/src/index.html`, `desktop.js`, `dashboard.js`; `main.cjs` creates a 1180×880 window | Original renderer and CSS; separate app ID and Tauri window; build-time initial-view value selects a page for deterministic review | Implemented; default wide dashboard and 640×540 dashboard visually checked |
| Live session and transcript cards | `observer.js` consumes the allowlisted observer snapshot; Electron `observer()` and `onObserverChanged()` map to `preview:observer` and `preview:observer-changed`; `transcriptPage()` maps to `preview:transcript-page` | Two synthetic bilingual final transcripts and one command-accepted event; visible-output status remains explicitly unverified | Implemented; full and narrow dashboard visually checked |
| Settings | `settings.js`, `cloud-settings.js`, `connections.js`; preload `environment`, `setTheme`, `saveSettings`, `pullSettings`, `profileTransfer`, `chooseAi4BharatModel`, and `startup`; main handles environment/theme/settings/profile/model/startup calls | Settings and connection pages use the real renderer. Save, probe, import/export, startup and device actions are disabled or fail closed; no credentials are in the fixture | Implemented; 640×540 packaged screenshot reviewed; saves and probes disabled |
| Saved sessions | `operator.js`; preload `operator(sessionId, action, value)`, `recoverSession`, `exportSession`, and `selectObserver`; main validates operator/session calls | Read-only synthetic Today/previous-day rows and preview text; resume/new-session/listening, recovery and export are unavailable | Implemented; narrow packaged dialog visually checked and fixture tests pass |
| Outline and notes | `outline.js`, `notes.js`; preload `editOutline`, `outlineOutputState`, `openOutlineOutput`, `closeOutlineOutput`; main delegates output to `outline-output.cjs` | Real outline/notes views show fixture content; editing, saving and separate output are unavailable | Implemented; narrow packaged outline screenshot reviewed; notes use the same renderer view mechanism |
| Operator controls | `operator.js`, `observer.js`; Electron `startEngine`, `stopEngine`, `clearOutput` map to Start, Stop and Panic; Electron command layer validates exact session/control IDs, current feed and allowlisted action before atomic inbox write | Tauri exposes only Start, Stop and Panic; it rechecks the current fresh QA snapshot and action authorization, then atomically writes the existing `desktop_control.py` inbox packet. Other commands stay unavailable | Implemented for the narrow QA allowlist; stale/unauthorized requests rejected |
| Python companion lifecycle | Electron `backend-manager.cjs`: process ownership, private profile, ready protocol, no implicit relaunch, explicit shutdown and close timeout; Python `desktop_backend.py` owns the engine | Explicit opt-in launch only; fixed temporary QA profile, `--verify-isolated`, fake providers/devices, protocol checks for PID/verification/guiImported, no implicit restart, status polling and bounded graceful shutdown. Close remains open/retryable if cleanup fails | Implemented for source QA mode; no packaged Python runtime launched |
| Local observer feed | Electron `engine-feed.cjs`: bounded, fresh feed validation and renderer envelope; Python publishes per-PID snapshots | Rust reads the owned PID feed under its QA profile; refuses symlinks, stale (>6s), oversized (>2 MiB), invalid JSON, PID mismatch and non-verification snapshots. JS wraps the snapshot for the shared renderer | Implemented for verification feed; no source user profile is read |
| Window and host services | Preload `windowState`, `setAlwaysOnTop`, update APIs, release links, theme and update/backend/outlines/appearance event subscriptions; `main.cjs` owns BrowserWindow, child backend, updater and native dialogs | Only QA launch, QA stop, fresh observer read and the three guarded engine actions are exposed. Theme, updater, shell, dialogs, native display, profile transfer, settings writes, cloud, bot and other controls remain unavailable | Deliberately unavailable |
| Secondary output window | `outline-display.html`, `outline-display.js`, Electron `OutlineOutput` | Existing renderer assets are embedded, but a second native Tauri window and placement controls are not opened | Not implemented in Phase 9 |
| Electron-only services | Electron `main.cjs` and `preload.cjs`: child ownership, native notifications, updates, dialogs, profile export, panic shortcut and bot control | Narrow fixture adapter exposes no real service and returns explicit unavailable errors | Deliberately unavailable |

Verification used the real source Python companion in `--verify-isolated` mode,
which reports `frozen=false`, `verification=true` and `guiImported=false`. It uses
only a temporary `VerseView-Tauri-Phase10/QA/Backend` profile. The exercise did
not start speech recognition, open a microphone, call a provider, contact
VerseVIEW or Discord, or read the production profile. Commands pass through the
existing Python atomic inbox and engine guards. The fixture's own
`COMMAND_ACCEPTED` event remains labeled synthetic, and visible VerseVIEW output
remains unverified. No packaged Python runtime, user-profile migration, restart
policy, settings transactions, real STT/audio, notes, outline, bot, native second
window, macOS host or installer was tested. `VV_PHASE9_INITIAL_VIEW` remains a
build-time-only test input; the packaged default opens the live dashboard.
