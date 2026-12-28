# Live settings and microphone handling

The Electron settings page and legacy GUI keep the sermon session active while saving supported changes. The Python backend validates the complete patch against the current settings revision and current device inventory. A stream replacement prepares its provider first, invalidates callbacks from the old generation, closes the affected capture, and then opens the replacement. Microphone changes replace both active streams; language, provider and provider-specific changes replace only the affected stream. Dual-stream changes add or remove only the secondary stream. Transcript buffers, delivery state, history, notes and session recovery remain owned by the same engine session.

## When settings take effect

| Setting group | Effect while listening |
| --- | --- |
| Detection confidence, confirmation, verification, Verse Interrupt, numeral mode, Smart Amen, clear timer, cooldown, dedup and Bible translation | Applied prospectively to later detection and delivery callbacks. |
| Pinned microphone or explicit Follow system default | Reconnects the active input stream(s). Follow system default can change only after the operator selects it. Pinned input never falls back. |
| Primary language/provider and its relevant credentials or tuning | Reconnects primary STT only. |
| Secondary enable/language/provider and its relevant credentials or tuning | Reconnects secondary STT only. |
| Sample rate/chunk and shared microphone identity | Reconnects both active STT streams. Old capture closes before replacement opens. A brief audio gap is expected. |
| VerseVIEW URL, connection integrations, schedule and model routing/provider settings | Saved for the next connection, next eligible operation, or next Start as appropriate. Current operations retain their existing configuration. |
| Auto-save notes | Used on the next Stop. |

While a replacement is pending, another settings save is rejected with a visible status. Stop and panic remain available. If a replacement input fails after the previous stream closed, the engine attempts to reopen the prior configuration. The settings store restores its prior values on failure. If that recovery also fails, the operator is told to stop and restart listening.

## Microphone behavior

Device discovery runs in the background on refresh, focus/wake and while settings are visible. Inventory revisions are separate from saved-settings revisions, so a hotplug scan does not discard a settings draft. Device labels include host information and distinguish identical names. Selection is saved by a stable identity; a missing pinned device blocks Start instead of selecting another input.

Follow system default is an explicit saved choice. The current OS default is identified during refresh; a changed default is switched through the same affected-stream reconnect path. If the OS has no input default, the UI reports that and retries discovery; pinned inputs remain available.

While listening, each STT provider reports a throttled level sample from audio it already read for recognition. The dashboard and legacy GUI distinguish a recent signal, quiet audio frames and no recent frames. They do not open another stream or retain/send the sampled audio for this meter. While stopped, **Test Microphone Briefly** opens only the selected input, reads a bounded local sample, discards it, and closes the PortAudio resources. Start cancels and waits for that short test to release its stream.

## Verification

Regression tests cover settings revisions, stale device selections, duplicate names, default-device identity changes, both stream roles, close-before-open ordering, provider staging failure, new-device open failure and recovery, Stop during replacement, stale callback generations, same-session preservation, short local mic-test cleanup, quiet vs no-frame reporting and settings rollback. Full-suite and package results are reported with the associated release.

Hardware and GUI acceptance is separate from deterministic tests. A physical Windows/macOS device switch, permission denial, wake/hotplug and microphone-level check must be performed on the target machines before claiming those live hardware behaviors as verified. A browser-driven settings UI check also requires the repository's optional Playwright setup.
