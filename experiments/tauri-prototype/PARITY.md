# Phase 9 UI parity checklist

Baseline: `origin/main` `e72f7c4a66ada063f63289ffbf214da6615a8e7a` (VerseView Detector v0.20.17).
The Tauri host loads the existing `desktop-preview/src/index.html` and its existing
renderer scripts/styles directly. Vite only resolves those assets, injects the
isolated fixture adapter before `desktop.js`, and optionally sets the renderer's
initial view for screenshot review; it does not fork dashboard business logic. The
adapter returns deterministic in-memory fixtures and rejects
engine, settings-write, display, cloud, bot and export operations.

| UI surface | Existing source and contract | Phase 9 fixture behavior | Result |
| --- | --- | --- | --- |
| Dashboard shell and navigation | `desktop-preview/src/index.html`, `desktop.js`, `dashboard.js`; `main.cjs` creates a 1180×880 window | Original renderer and CSS; separate app ID and Tauri window; build-time initial-view value selects a page for deterministic review | Implemented; default wide dashboard and 640×540 dashboard visually checked |
| Live session and transcript cards | `observer.js` consumes the allowlisted observer snapshot; Electron `observer()` and `onObserverChanged()` map to `preview:observer` and `preview:observer-changed`; `transcriptPage()` maps to `preview:transcript-page` | Two synthetic bilingual final transcripts and one command-accepted event; visible-output status remains explicitly unverified | Implemented; full and narrow dashboard visually checked |
| Settings | `settings.js`, `cloud-settings.js`, `connections.js`; preload `environment`, `setTheme`, `saveSettings`, `pullSettings`, `profileTransfer`, `chooseAi4BharatModel`, and `startup`; main handles environment/theme/settings/profile/model/startup calls | Settings and connection pages use the real renderer. Save, probe, import/export, startup and device actions are disabled or fail closed; no credentials are in the fixture | Implemented; 640×540 packaged screenshot reviewed; saves and probes disabled |
| Saved sessions | `operator.js`; preload `operator(sessionId, action, value)`, `recoverSession`, `exportSession`, and `selectObserver`; main validates operator/session calls | Read-only synthetic Today/previous-day rows and preview text; resume/new-session/listening, recovery and export are unavailable | Implemented; narrow packaged dialog visually checked and fixture tests pass |
| Outline and notes | `outline.js`, `notes.js`; preload `editOutline`, `outlineOutputState`, `openOutlineOutput`, `closeOutlineOutput`; main delegates output to `outline-output.cjs` | Real outline/notes views show fixture content; editing, saving and separate output are unavailable | Implemented; narrow packaged outline screenshot reviewed; notes use the same renderer view mechanism |
| Operator controls | `operator.js`, `observer.js`; preload `startEngine`, `stopEngine`, `resolveCandidate`, `clearOutput`, `sendSuggestion`, `botControl`, `setAlwaysOnTop`, and panic-shortcut APIs; main checks session IDs and command policy | Safety controls are shown from the source renderer but disabled; no engine or presentation command is implemented | Implemented; guarded actions explicitly rejected |
| Window and host services | Preload `windowState`, `setAlwaysOnTop`, update APIs, release links, backend APIs, theme and update/backend/outlines/appearance event subscriptions; `main.cjs` owns BrowserWindow, child backend, update and native dialogs | Host methods return unavailable/read-only state; no child process, updater, shell, dialog or native window command is wired | Deliberately unavailable |
| Secondary output window | `outline-display.html`, `outline-display.js`, Electron `OutlineOutput` | Existing renderer assets are embedded, but a second native Tauri window and placement controls are not opened | Not implemented in Phase 9 |
| Electron-only services | Electron `main.cjs` and `preload.cjs`: child ownership, native notifications, updates, dialogs, profile export, panic shortcut and bot control | Narrow fixture adapter exposes no real service and returns explicit unavailable errors | Deliberately unavailable |

No Python companion, local feed, microphone, provider, browser automation session,
real user profile, settings file, credential, network delivery or updater is
connected. The fixture adapter is intentionally the only Tauri-facing bridge;
it does not invoke Electron IPC names or add privileged Tauri commands. A
`COMMAND_ACCEPTED` fixture event is labeled synthetic and the existing UI still
says that visible VerseVIEW output is unverified. `VV_PHASE9_INITIAL_VIEW` is a
build-time-only test input that selects the renderer's starting page; the packaged
default opens the live dashboard.
