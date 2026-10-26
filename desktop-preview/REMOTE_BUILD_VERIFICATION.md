# Remote-enabled Mac rebuild

Verified on October 25, 2026 (America/Chicago).

- Build: `2026-10-26T04-26-51-818Z-40cc2c82-darwin-arm64` (build identifiers use UTC).
- Target: macOS Apple Silicon / arm64.
- App version: 0.15.8, with a new build identifier.
- Backend: rebuilt from the current Python sources with the existing PyInstaller spec.
- Build dependencies: the pinned versions recorded in the previous native build.
- Signing: local ad-hoc signatures; no public release or notarization performed.

## Deliverables

- [Ready-to-run app](<out/2026-10-26T04-26-51-818Z-40cc2c82-darwin-arm64/VerseView Detector-darwin-arm64/VerseView Detector.app>)
- [Single-app ZIP](out/deliverables/2026-10-26T04-26-51-818Z-40cc2c82-darwin-arm64.zip)
- [SHA-256 checksum](out/deliverables/2026-10-26T04-26-51-818Z-40cc2c82-darwin-arm64.zip.sha256)
- [Archive verification](out/deliverables/2026-10-26T04-26-51-818Z-40cc2c82-darwin-arm64-archive-verification.json)
- [Build provenance](out/2026-10-26T04-26-51-818Z-40cc2c82-darwin-arm64/provenance.json)

Archive SHA-256: `bb33fa14aea0a63459b09da86c391163bbd7ec9529cec7cfb4672e2309743df0`.
Size: approximately 181 MB.

## Results

| Check | Result |
| --- | --- |
| JavaScript syntax and offline desktop CSP | PASS |
| Frontend and web-server unit tests | 119 passed |
| Python regression suite | 272 passed |
| Frozen backend startup and recovery | PASS |
| Frozen suggestions, outline, bot, sync and connection checks | PASS |
| Packaged source/runtime inventory | PASS, 68 files verified |
| Native backend source manifest against current engine sources | PASS |
| Packaged Remote menu, browser assets and authenticated API | PASS |
| Packaged backend launched through Remote API; explicit start, shared speech, stop and close | PASS with synthetic services |
| Remote server reuse, shutdown and pairing invalidation on restart | PASS |
| Deep/strict app signature verification | PASS |
| ZIP extraction and extracted frozen backend startup | PASS |
| Same-path update and rollback-copy creation in a temporary installation | PASS |
| SHA-256 sidecar verification | PASS |

The backend test fixtures were updated to include the engine field required by
the current approval controls. Their original assertions remain in place.
The desktop Remote acceptance test now supports a packaged executable and uses
an ephemeral port only for its isolated QA instance, leaving the operator's
existing localhost server untouched.

Tests used separate QA profiles with fake microphone, speech providers and
presentation. Physical audio, real cloud services, phone/tablet access and
Windows/Intel Mac builds were not tested in this rebuild.

The existing installed app and production settings were not replaced. The
previously running standalone browser server and its owned backend were left
running. That server occupies port 8787; stop the standalone host before starting
the rebuilt desktop app's Remote server on that port. Closing a browser tab
alone does not stop its standalone host.

## Source commit scope

The build above includes the working tree's existing approval, shortcut and
transcript edits. Those independent changes are not included in the source-only
Remote commit. Its isolated staged snapshot passed 113 frontend tests, 267 Python
tests, JavaScript syntax/offline-CSP checks, and the desktop Remote menu smoke
test. The differing test totals reflect the unrelated work left uncommitted.

See [Remote usage](WEB_REMOTE.md) for pairing, host profiles and browser behavior.
