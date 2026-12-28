# VerseView-Detector

Windows and macOS desktop detector for live Bible-reference recognition and guarded VerseVIEW delivery. The Python engine owns capture, STT, session state and the legacy desktop UI; `desktop-preview/` contains the Electron dashboard and packaged host.

## Settings while listening

The Electron Settings page and legacy GUI can save supported settings without ending a sermon session. Detection behavior applies prospectively. Microphone and STT changes reconnect only affected capture streams, show the reconnect state and keep Stop and panic available. Device discovery is nonblocking; pinned inputs do not fall back when unavailable. Follow system default is an explicit setting. Live input meters reuse the active capture; the stopped-only microphone test reads a short local sample and discards it.

See [live settings and microphone verification](docs/LIVE_SETTINGS_VERIFICATION.md) for field timing, recovery behavior and platform acceptance limits. See [desktop preview setup and verification](desktop-preview/README.md) for packaging, integration tests and release workflow.
