# Tauri UI and companion parity checklist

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
| Live session and transcript cards | `observer.js` consumes the allowlisted observer snapshot; Electron `observer()` and `onObserverChanged()` map to `preview:observer` and `preview:observer-changed`; `transcriptPage()` maps to `preview:transcript-page` | Native mode uses only the current Python session snapshot. Full-history paging returns unavailable/empty for that exact session, never the fixture transcript; the mock fixture remains only before QA attach | Implemented with the explicit history limit; visible-output status remains unverified |
| Settings | `settings.js`, `cloud-settings.js`, `connections.js`; preload `saveSettings`, `pullSettings`, `profileTransfer`, model picker, startup and provider operations | Real settings renderer. Rust accepts only a non-secret allowlist; one `mic_device_key` may pass only to Python's revision/device validation against the QA inventory. Provider sentinels stay in the disposable QA settings file, not the command payload | Fresh synthetic device selection and dual-stream/detection save tested in Python verification; no real provider or device used |
| Saved sessions | `operator.js`; preload `operator(sessionId, action, value)`, `recoverSession`, `exportSession`, and `selectObserver` | Real session chooser renderer; guarded list, preview, save, resume and new-session commands route only when Python currently authorizes the action | Session listing command checked in source QA. Empty-session preview/resume and export are not claimed as end-to-end tested |
| Outline and notes | `outline.js`, `notes.js`; preload `editOutline`, `outlineOutputState`, `openOutlineOutput`, `closeOutlineOutput` | Existing outline edit routes through Python's revision guard. Notes route reaches the Python minimum-input guard; no synthetic completion is substituted for missing transcript length. Separate display is unavailable | Outline edit and insufficient-input notes rejection tested; no generated notes or native output window claimed |
| Operator controls | `operator.js`, `observer.js`; Electron `startEngine`, `stopEngine`, `clearOutput` map to Start, Stop and Panic; Electron command layer validates exact session/control IDs, current feed and allowlisted action before atomic inbox write | Tauri rechecks owned/ready verification status, fresh exact session/control IDs, Python's current action list and bounded per-action fields. It returns the renderer's `{id, action, outcome:'submitted'}` acknowledgement shape after the atomic inbox write | Synthetic bridge acknowledgements and renderer-disabled selection state tested. Panic, manual verse send and automatic display remain disabled by verification-mode guards; no VerseVIEW display is asserted |
| Python companion lifecycle | Electron `backend-manager.cjs`: process ownership, private profile, ready protocol, no implicit relaunch, explicit shutdown and close timeout; Python `desktop_backend.py` owns the engine | Explicit opt-in launch only; per-run temporary profile under `VerseView-Tauri-Phase11/QA`, `--verify-isolated`, fake stream tasks, blocked/mock transports, PID/verification/guiImported checks, no implicit restart, serialized status polling and bounded graceful shutdown | Source-mode lifecycle and shutdown tested; no packaged Python runtime launched |
| Local observer feed | Electron `engine-feed.cjs`: bounded, fresh feed validation and renderer envelope; Python publishes per-PID snapshots | Rust reads the owned PID feed under its QA profile; refuses symlinks, stale (>6s), oversized (>2 MiB), invalid JSON, PID mismatch and non-verification snapshots. JS wraps the snapshot for the shared renderer | Implemented for verification feed; no source user profile is read |
| Window and host services | Preload `windowState`, `setAlwaysOnTop`, update APIs, release links, theme and update/backend/outlines/appearance event subscriptions; `main.cjs` owns BrowserWindow, child backend, updater and native dialogs | QA launch/stop, observer reads, approved non-secret settings, session, outline and safe engine actions only. Theme/updater, host dialogs, credential sync, cloud settings, bot, log webhook and profile transfer remain unavailable | Deliberately unavailable |
| Secondary output window | `outline-display.html`, `outline-display.js`, Electron `OutlineOutput` | Existing renderer assets are embedded, but a second native Tauri window and placement controls are not opened | Not implemented in Phase 9 |
| Electron-only services | Electron `main.cjs` and `preload.cjs`: child ownership, native notifications, updates, dialogs, profile export, panic shortcut and bot control | Narrow fixture adapter exposes no real service and returns explicit unavailable errors | Deliberately unavailable |

Verification used the source Python companion in `--verify-isolated` mode,
which reports `frozen=false`, `verification=true` and `guiImported=false`. It
uses a per-run temporary Phase 11 QA profile with synthetic sentinel credentials
only; stream tasks and the VerseView controller are mocks, network calls are
blocked or replaced, and the source profile is never read. It tested guarded
settings save, dual stream configuration, Start/Stop with session rollover,
outline edit, session listing and the notes minimum-input guard. It did not
open a microphone, contact a provider, send to VerseVIEW or Discord, or observe
a real display. No actual STT, manual/automatic verse delivery, ONWARDS/Auto,
bot/log controls, credential/profile transfer, packaged Python runtime, native
second window, macOS host or installer was tested. `VV_PHASE9_INITIAL_VIEW`
remains a build-time-only test input; the packaged default opens the dashboard.

## Phase 12 matched checks

On the same Windows host, the actual built Tauri executable hosted the existing
renderer against a fresh, uniquely named, pre-provisioned synthetic profile.
The profile used fake devices/providers and a no-capture microphone. Through the
visible UI and Rust-to-Python command bridge, the run saved a changed confidence
setting (75% to 76%), opened the session chooser, submitted one `new_session`
and one Start, closed the chooser, showed `Listening`, then submitted one Stop
and showed `Stopped`. The observer recorded exactly one request each for
settings save, `new_session`, Start and Stop. The owned companion and Tauri app
then closed cleanly. No real speech, microphone, provider, VerseVIEW display or
Discord action was involved.

The earlier visible acceptance trace records UI invoke, Rust handler entry and
manager lock acquisition, child spawn, ready-channel receipt, state commit, IPC
resolve, and renderer-ready update. In that built executable, ready arrived
1.37 seconds after the UI launch click; earlier actual builds reached ready in
0.64 and 2.4 seconds. The reported
more-than-20-second wait was not reproduced: it came from observing/clicking an
older Tauri window (PID 12020) while the new build was PID 28568. That attempt
contained no launch event and is excluded. The adapter recomputes readiness on
every periodic poll and retries a failed observer read only while independent
backend status confirms the same owned ready child generation and PID. It
recovers without a direct `observer()` call. Tests cover first-launch and
attached-session recovery; ownership loss clears stale session data. Exact
command results and control IDs still gate session changes and Start completion.

The launch investigation found no 20-second startup in the earlier traced run;
the apparent delay came from acting on an older Tauri window, and that run had
no launch invoke. The candidate publishes one owned pending child and polls the
ready channel without holding the manager lock. `READY_TIMEOUT` is the sole
20-second readiness deadline: the Tauri caller has no competing timeout and
does not shut down a generation after its own wait. Readiness means the child
emitted a protocol line that Rust received and validated; it does not prove
speech capture, provider connection, or audio availability. Shutdown retains
the child until process exit is observed. Its existing 30-second graceful
shutdown deadline is separate from a 2-second bounded forced cleanup. Failed
cleanup retains ownership, reports the problem, blocks replacement launches,
and can be retried. Close is bound to the current launch generation and cannot
finish while any child is owned. A stale close completion cannot release a
newer launch gate. These deadlines were not increased.

The final release-mode no-bundle candidate was launched from its exact
`target/release/verseview-tauri-ui-experiment.exe` path with a fresh, uniquely
named profile containing synthetic-only provider sentinels and the no-audio
verification device. Visible UI interaction saved settings, opened the session
chooser, submitted exactly one `new_session` and one Start, and the chooser
closed after the correlated Start acknowledgement. The observer trace recorded
one transient snapshot read failure during rollover, followed by polling-only
recovery for the same owned companion and correlated Start. The UI showed
Listening. One Stop was submitted, the UI showed Stopped and `Stopped session
saved.`, and the companion then reported `Backend closed cleanly`. The app
window closed and the owned child exited. No real audio or external delivery
occurred.

Rust tests cover delayed and absent readiness, duplicate launch, child exit,
Close during a delayed launch, and stale close generations. The final visible
trace records the readiness protocol observation, validation/state commit and
renderer resolve; measured launch-to-ready observation was about 0.63 seconds
in this run. Trace events are allowlisted and periodic poll entries are
deduplicated, but each retained event synchronously creates/appends a JSONL
record. This instrumentation overhead was not separately benchmarked, so this
trace is lifecycle evidence, not a production latency measurement.

Offline checks on the final candidate worktree: Python `python -m unittest
discover -s tests` passed 461 tests; desktop-preview `npm test` passed 151 with
1 skipped, and `npm run check` passed; Tauri `npm test` passed 10, `npm run
check` passed, `cargo +1.98.1 fmt --check` passed, and `cargo +1.98.1 test`
passed 10 tests.
The Electron Playwright session-chooser scenario remains unavailable because
the Playwright Node dependency is not installed, so Electron chooser UI was not
re-run end to end in this phase. No claim is made for visible VerseVIEW display,
actual microphone/audio, external STT, paid/cloud AI, Discord, macOS, packaging
or installer parity. Shell and fixture tests do not replace those platform or
service checks.
