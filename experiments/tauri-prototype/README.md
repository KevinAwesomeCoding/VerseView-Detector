# VerseView Tauri UI experiment

This isolated Windows experiment hosts the existing `desktop-preview/src`
dashboard and its renderer modules inside a Tauri WebView. The production
business logic remains in the existing source tree. Vite embeds those files
into `dist`; the Tauri release executable loads only the embedded assets and
does not need a Vite server at runtime.

`public/tauri-fixture-adapter.js` supplies a deterministic, read-only snapshot
for visual UI review. The English/Malayalam text, saved sessions and accepted
command are synthetic. All backend, microphone, provider, saving, delivery,
outline-output, Discord, credential and updater actions are unavailable. The
UI labels the synthetic state, and the visible accepted command does not claim
that VerseVIEW displayed a verse. See [PARITY.md](PARITY.md) for the source and
contract inventory.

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

## Phase 10 QA companion

The Tauri window remains read-only by default. To manually exercise the existing
Python companion, set `VV_PHASE10_ENABLE_QA_COMPANION=1`,
`VV_PHASE10_PYTHON` to a Python executable, and `VV_PHASE10_REPO_ROOT` to the
VerseView repository root before launching the built executable. The adapter
launches `desktop_backend.py --verify-isolated` with a temporary
`VerseView-Tauri-Phase10/QA/Backend` profile. It does not copy any source
profile/settings or run microphone capture, speech recognition or external
delivery. Only allowlisted Start, Stop and Panic commands can be sent, and the
verification backend normally reports no authorized actions. Use the visible
Stop QA companion button and close the app to verify cleanup.

This source-mode QA integration does not bundle Python or the detector runtime,
and it is not full feature parity. Real microphone/provider use, session
recovery, settings transactions, notes, outline, bot, second native display,
macOS packaging and physical Mac acceptance remain unverified.
