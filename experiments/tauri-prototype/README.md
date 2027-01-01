# VerseView Tauri UI experiment

This isolated Windows experiment hosts the existing `desktop-preview/src`
dashboard and its renderer modules inside a Tauri WebView. The production
business logic remains in the existing source tree. Vite embeds those files
into `dist`; the Tauri release executable loads only the embedded assets and
does not need a Vite server at runtime.

`public/tauri-fixture-adapter.js` defaults to deterministic in-memory fixtures.
Its opt-in Phase 11 mode can launch the existing Python companion with
`--verify-isolated` in a dedicated temporary QA profile. That mode exercises
only the Python verification harness: stream tasks and VerseVIEW controller
are mocks, network requests are blocked or replaced, and transcript content is
synthetic. It does not open a microphone or connect to a provider, VerseVIEW,
Discord, or any profile outside the QA directory. See
[PARITY.md](PARITY.md) for the action and integration limits.

## Build

Baseline: clean `origin/main` v0.20.17 at `e72f7c4a66ada063f63289ffbf214da6615a8e7a`.

Requirements used on this Windows 11 Pro x64 host: MSVC Build Tools 2022,
WebView2 Runtime 159.0.4402.78, Node 26.14.0, npm 11.21.3 and Rust/Cargo 1.98.1.
Run from an x64 Native Tools Command Prompt:

```powershell
cd desktop-preview
npm ci
cd ..\experiments\tauri-prototype
npm ci
$env:RUSTUP_TOOLCHAIN = '1.98.1'
npm run tauri -- build --no-bundle
```

The build copies only the existing local Lucide asset into the generated Tauri
bundle. The resulting `.exe` works without a Vite development server. No
installer or release bundle is configured or produced. The app identifier and
product name are distinct from the production Electron app; no updater or
production profile path is configured.

## Verification

```powershell
npm run tauri -- build --no-bundle
npm test
npm run check
cargo fmt --manifest-path src-tauri/Cargo.toml -- --check
cargo test --manifest-path src-tauri/Cargo.toml
```

Existing Electron checks remain unchanged and run from `desktop-preview`:

```powershell
npm test
npm run check
```

## Phase 11 QA companion

The deterministic fixture remains the default. To launch the existing Python
companion from the built executable, set `VV_PHASE11_ENABLE_QA_COMPANION=1`,
`VV_PHASE11_PYTHON` to a Python executable, and `VV_PHASE11_REPO_ROOT` to the
VerseView repository root. The companion runs `desktop_backend.py
--verify-isolated` with a unique per-process temporary directory under
`VerseView-Tauri-Phase11/QA/Backend-<pid>-<nonce>`. Tests may set the validated,
single-segment `VV_PHASE11_PROFILE_NAME`. It does not copy settings or
credentials from the source profile.
The Rust command bridge checks the latest observer PID, session, control ID,
action allowlist and bounded payload before atomically staging a command for
Python's existing guards.

Synthetic verification covers safe settings changes, dual stream configuration,
Start/Stop, session rollover, outline editing, guarded session listing, and the
minimum transcript requirement for notes. The fake stream tasks emit only
synthetic text; the VerseView controller is a mock and cannot display anything.
Provider integrations, audio capture, actual runtime stream switching, manual
or automatic VerseVIEW delivery, ONWARDS/Auto, transcript webhook, bot controls,
credential/connection editing, profile transfer, device tests and the separate
outline window remain unavailable or unverified. This source-mode integration
does not bundle Python and is not full live feature parity. Physical mic and Mac
acceptance remain unverified.
