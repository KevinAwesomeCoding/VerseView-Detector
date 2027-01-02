# Blood native dashboard experiment

This is a disposable, fixture-only native UI experiment using Blood v0.0.30. It is not connected to the VerseView engine, saved profiles, audio capture, VerseVIEW, Discord, or any network service. Start/Stop only changes the local preview label and counter.

## Phase 16 feasibility

The VerseView source baseline is `e72f7c4a66ada063f63289ffbf214da6615a8e7a` in the isolated `codex/phase16-blood-feasibility` worktree. Blood's pinned release is v0.0.30 from source commit `c28f09053cb2fdabfd3bd6ee6aa8222ad3614309`; it is early pre-alpha. Windows x64 is experimental. macOS arm64 is an official release target; macOS x64 is listed as cross-compile-only with no CI/release binary. That target listing does not establish native UI support on Intel Mac. Keep Electron Intel builds as a compatibility requirement until an Intel native UI build and runtime test exist.

A minimal Windows native executable built and ran with the official portable LLVM 18.1.8 archive kept in `%LOCALAPPDATA%\Temp` and the machine's existing MSVC/Windows SDK. No system-wide compiler install was performed. UI windowing is still experimental in this Blood release.

## Phase 17 UI evidence

The Blood `pkg/ui` dashboard builds and opens on Windows x64. The 560x620 fixture window displayed English and Malayalam; DirectWrite rendered Malayalam glyphs, longer lines wrapped, and the transcript pane scrolled. Accessibility inspection exposed the title, state labels, both transcript cards, and Start/Stop/Reset buttons. The buttons only change local preview state. No manual microphone, engine, delivery, or VerseVIEW action is wired.

## Rebuild on the measured Windows host

Use the Blood v0.0.30 Windows compiler archive, portable LLVM 18.1.8 Clang/lld, and the existing MSVC C++ desktop tools and Windows SDK. Keep the compiler paths temporary to the shell:

```powershell
$bloodRoot = "$env:LOCALAPPDATA\Temp\vv-phase16-blood-v0.0.30"
$llvmBin = "$bloodRoot\llvm-portable\clang+llvm-18.1.8-x86_64-pc-windows-msvc\bin"
$env:PATH = "$llvmBin;$env:PATH"
$env:BLOOD_STD_STORE = "$bloodRoot\share\blood\std-store"

blood check
blood build verseview_blood_dashboard.main -o "$env:LOCALAPPDATA\Temp\verseview-blood-experiment.exe"
```

The generated executable is intentionally not stored in Git. This folder is experimental only and is not a release package.
