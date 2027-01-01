# VerseView 0.20.14 Mac investigation | Windows implementation handoff

Reviewed investigation for the Windows implementation team. All references use add8478e3e6dd4b73129ee9cb64141eeec9374c2 on origin/main. The original local main at 2ff718c8d0ea7564eff4ce4b0ef03b67e27052a6 has unrelated changes and was excluded. The test host runs macOS 27.2.1 on Apple M5 arm64. The installed app reports 0.20.14 and has an arm64 executable. The installed and QA Resources/backend/backend-manifest.json files both name that exact source revision and list identical hashes for 32 source files. This establishes manifest agreement, without assuming identical binaries.

## Decision

**Withhold live-service acceptance.** Fix packaged settings migration first, resolve protected browser transfer separately, and require Mac distribution acceptance before public rollout. Retest the emergency shortcut and device discovery in a controlled environment. No parser regression was established in the tested cases. The evidence does not certify a live sermon workflow.

This report combines Luna’s primary Mac investigation with independent review of implementation, tests, archive contents, source manifests and saved run data. The supervisor also reproduced the browser adapter problem with a synthetic packet. No application fixes were applied.

| Order | Windows implementation action | Acceptance evidence |
|---|---|---|
| 1 | Restore the missing runtime dependency and enforce package completeness | Installed artifact and packaged transfer round trip, including Windows |
| 2 | Resolve the browser password contract | Browser-level protected transfer or explicit unsupported status |
| 3 | Separate production Mac distribution from test signing | Signed, notarized release with a successful clean first launch |
| 4 | Isolate fixture failures and high-impact unknowns | Operator-choice, emergency control, watcher, device and replay tests |
| 5 | Schedule controlled live acceptance | Permission, physical audio, STT, provider routing and visible output documented independently |

## P1 · High · Packaged settings transfer cannot load a required module

**Confirmed on macOS arm64.** Treat as a release blocker for profile migration. The same packaging filter covers Windows and Intel builds. Their archives have not been inspected.

1. Use an isolated QA profile, frozen backend and packaged executable with desktop-preview/tests/connections-ui.cjs:16–17,30–33. Prepare connections, invoke import and select the synthetic Google JSON fixture. The packaged IPC call reports that ./portable-crypto.cjs cannot be found instead of processing the import.
2. List Contents/Resources/app.asar on the installed 0.20.14 app using @electron/asar. Confirm that profile-transfer.cjs and session-export.cjs are present and portable-crypto.cjs is absent. Both callers in the installed archive matched the investigated source byte for byte.
3. As a separate regression, prepare a credential-free settings export and save it with a synthetic password. Expect an encrypted file that can be imported into an empty QA profile. This export failure is predicted from code, independently of the observed import failure.

**Cause, high confidence.** Under desktop-preview, scripts/package.cjs:54–60 excludes the dependency and scripts/verify-package.cjs:19,31 neither permits nor requires it. main.cjs:277–285 routes transfers to profile-transfer.cjs:4–14, which needs the module to identify even ordinary JSON, and session-export.cjs:19–24, which needs it for every connections export. The ordinary notes path skips this branch. Archive verification passed despite the omission.

**Fix and regression.** Add the module to packaging and both verifier lists. Check the packaged callers’ local runtime dependencies in CI. Run the packaged fixture on macOS and Windows for plain JSON, synthetic Google JSON and encrypted settings round trips with credentials excluded and explicitly included. Verify cancellation, wrong-password rejection and unchanged prior settings on failure. Reject a test archive missing the dependency. Preserve encryption.

## P1 · High · Browser settings transfer drops the password

**Confirmed at API level on macOS, shared browser code.** Separate from the archive defect. Browser end-to-end behavior remains unverified. Under desktop-preview, src/connections.js:39 passes a password to profileTransfer. src/web-bridge.js:156–161 ignores it and web-api.cjs:46–55 forwards no password. session-export.cjs:19–22 requires one for connections. portable-crypto.cjs:6–7,12–13 rejects a missing password. Encrypted import failure is inferred from profile-transfer.cjs:13. Plain JSON import does not need this argument.

**Reproduce.** In source Node with the module available, create a temporary profile with Exports/<32-hex-id>.txt containing {}. Mock a connected managed session and ready owned manager sharing one PID. Set control.connections.export to that ID, matching SHA-256 and include_credentials false. Call createWebApi({observer,manager}).profileTransfer(sessionId,id,'export',false) as the bridge does. The valid packet fails password validation. Calling exportSession with the same reader, manager, session, export ID, scope connections, a synthetic valid password and an in-memory delivery callback returned a buffer. The probe removed its temporary profile.

**Fix and regression, high confidence.** Define the supported browser transfer contract. If transfer is supported, preserve password protection through a reviewed secure transport or local browser handling. Otherwise hide unsupported controls with a desktop instruction. Do not send passwords over unprotected HTTP or fall back to plaintext. Test the actual browser bridge with synthetic data for protected export, import, cancellation, wrong password and absence of sensitive fields from logs. Existing tests/web-server.test.cjs:131–153 exercise JSON uploads, which cannot establish protected transfer.

## P1 · High for public distribution · Mac execution assessment rejected

Confirmed macOS distribution limitation. The installed copy opened on this Mac. A clean, quarantined first launch on another Mac was not tested. From Terminal set `app="/Applications/VerseView Detector.app"` and run the following read-only checks.

| Check | Installed result |
|---|---|
| `codesign -dv "$app"` | Ad hoc, no Team ID |
| `codesign --verify --deep --strict "$app"` | Exit 0 |
| `spctl --assess --type execute -vv "$app"` | Rejected, exit 3 |

**Expected and cause.** Public distribution should pass the execution assessment. The installed signature matches the documented local test signing procedure, with high confidence (desktop-preview/scripts/package.cjs:39,72–83 and desktop-preview/README.md:366,380–381). Successful signature verification alone does not establish distribution approval. The assessment did not identify a more specific rejection reason.

**Recommendation and regression.** Keep ad hoc artifacts labeled for testing. For public Mac releases use Developer ID signing and notarization, staple the ticket, and assess the exact distributed artifact. Verify normal first launch from a fresh quarantined download on each supported Mac architecture without disabling system protections.

## P2 · Confirmed test reliability defect · Session chooser times out before exercising Start

**Impact and scope.** Medium for automated acceptance. Reproduced on Apple Silicon. The test and renderer logic are shared with Windows. Windows reproduction and end-user impact remain unverified.

**Reproduce.** Use the specified revision, Node 24, the locked Electron 44.9.0 dependency, Playwright with access to Electron, and a frozen QA backend. In desktop-preview run `node tests/session-chooser-ui.cjs` with the existing synthetic fixture. Let automatic preparation finish before the first click. Observe the locator for Prepare speech setup lose its target at line 14. Compare with an isolated copy omitting only line 14 and retaining the readiness check on line 15.

**Expected and observed.** The harness should wait for a stopped, ready engine and then exercise the session dialog. The original click timed out when the element detached. The comparison emitted PASS for chooser opening, cancel without starting, new and resumed sessions starting once, and dual-stream edits. The shell wrapper then failed assigning zsh’s read-only status variable. Cleanup was verified separately. This is assertion evidence, not a clean wrapper exit.

**Cause and confidence.** High. desktop-preview/src/consumer.js:79–84 automatically prepares settings on observer initialization. desktop-preview/src/settings.js:63 renders the setup button only while settings or draft are absent. The test assumes it remains clickable. desktop-preview/tests/session-chooser-ui.cjs:11 runs source Electron, even when PREVIEW_EXECUTABLE is supplied. Packaged setup coverage comes separately from tests/session-setup-ui.cjs:11.

**Narrow fix and regression.** Replace the unconditional click at lines 14–15 with a bounded wait for a connected managed session with Start available, stopped state and zero prior starts. Fail with sanitized diagnostics on timeout. Run fast and delayed preparation cases on Mac and Windows. Preserve lines 16–54 including cancellation, double-click resume and exact start counts. Audit the same selector in desktop-preview/tests/ at chapter-watcher-ui.cjs:24, connections-ui.cjs:20,43, detection-backend-ui.cjs:28, live-layout-ui.cjs:25, new-session-ui.cjs:31, notes-ui.cjs:31, suppressed-review-ui.cjs:28 and verse-tools-ui.cjs:14. A shared selector alone does not prove failure.

## P2 · Confirmed obsolete Discord assertion · Manual navigation

Medium risk to acceptance quality, shared code, observed on macOS. With the frozen QA backend and fake bot transport, run desktop-preview/tests/bot-ui.cjs, select the observer, start the bot and wait for /close. Lines 31–43 expect only John 3:19 and 3:20 followed by two suppressions. Observed 3:19, 3:20, 3:19, 3:19. This matches intended manual goto, next, previous and present. Confidence high from vv_streaming_master.py:6280–6309, tests/test_delivery.py:333–346 and desktop-preview/scripts/smoke-bot.py:59–63. Update the UI fixture and its description. Assert four ordered accepts with distinct command IDs matched to the four routes. Retain negative controls for automatic repeats and uncertain delivery. No production dedup change warranted. Command acceptance does not demonstrate visible output.

## P2 · Recovery layout test targets retired theme selector

Medium acceptance impact. Shared UI, observed on macOS. In desktop-preview/tests/recovery-ui.cjs:85–95 reach enabled restore, set the first window width and layout, then select a theme. Line 91 times out instead of measuring restore visibility and overflow. High confidence that the locator is obsolete. src/dashboard.js:103,155,220 under desktop-preview uses Settings theme buttons. Mirror tests/diagnostics-ui.cjs:16, verify the active theme, return to the recovery surface, and test all 3 widths × 2 layouts × 6 themes with restore enabled. Check tests/bot-ui.cjs:49 for the same selector after fixing its earlier assertion. An adapted recovery test subsequently passed all 36 combinations, including a checkpoint after forced QA child termination, stale revisions and saved-preview separation. The original locator remains broken.

## P2 · Verse tools test waits for listening without choosing a session

Medium acceptance impact. Shared UI, observed on macOS. Run desktop-preview/tests/verse-tools-ui.cjs:26–33, select John 3:9, close the narrow chapter dialog, press Start and wait for running. The original wait timed out. Expected manual Start to open the chooser and stay stopped until confirmation. High confidence in the missing chooser step from desktop-preview/src/consumer.js:49,75–76. Verify the dialog and stopped state, choose New session and listen per tests/session-chooser-ui.cjs:17–25, reacquire the current session and verify exactly one start, then check synthetic delivery and rejection. Do not bypass the operator choice in production.

## P2 · Observer replay times out · Managed engine replaces the fixture

Medium test impact. macOS reproduction, shared selection logic. Set OBSERVER_PYTHON to the isolated interpreter, run desktop-preview/tests/observer-ui.cjs with its empty observer directory, wait for the waiting card, start replay and wait for connected (lines 38–52). John 3:16 never satisfied the DOM check. The expected developer card displays the last accepted reference on the selected feed, with visible output unverified (desktop-preview/src/observer.js:213–217).

**Confirmed feed switch, high confidence.** tests/replay_engine.py:51–56 flushes an accepted event before emitting its PID and candidate ID. A connected UI may be observing another process. src/consumer.js:28–35,79–84 can launch a managed engine. main.cjs:94–95,131–134,357–364 then replaces the fixture directory with the managed profile’s Observer directory and selects the managed PID. engine-feed.cjs:342–354 supports an explicit selection. The timeout alone does not prove engine or renderer loss.

**Diagnostic and regression.** Match the fixture’s PID and accepted candidate ID to the selected snapshot before asserting the DOM. Isolate observer-only fixtures from automatic backend preparation. Exercise empty, single, ambiguous and explicitly selected feeds, preserving the normal managed launch test. If identity and event already match, investigate rendering instead.


**Order-sensitive result.** Starting replay first allowed the packaged UI to show John 3:16. The later Activity assertion at tests/observer-ui.cjs:60–64 did not find the expected ID. Developer Activity renders candidate IDs in src/dashboard.js:152 and src/observer.js:233–235. The identity probe recorded replay PID 42661 with an accepted candidate followed by engine PID 42667 with no events. Activity correctly showed an empty list for the second process. This identifies a fixture isolation problem. It does not establish a production delivery failure.

## P2 · Warmup fixture incorrectly flags a model name as a credential

Medium test impact, shared code. In desktop-preview/tests/warmup-ui.cjs:11–14 use the provided synthetic STT key, local token and model name. Run the packaged failure scenario and inspect the broad prefix check at lines 50–51. The model name triggered the snapshot assertion. The expected behavior is to expose selectable model names while withholding credentials. Luna traced the matches to model fields under local targets and saved/active settings. Neither credential sentinel was present in the inspected snapshot. The inspected page markup also passed the prefix check.

High confidence in a test false positive. desktop_connections.py:32–41 intentionally publishes model identifiers. Give the model a distinct nonsecret fixture label and assert absence of each exact credential sentinel in the snapshot and page. Verify the expected model field is present. The subsequent theme selection at lines 78–79 needs the Settings-button update described above. This narrow check does not establish confidentiality across all app surfaces.

## Remaining acceptance risks

These are P2 investigation items, not established application defects. Each result was observed on macOS ARM64. UI paths below are relative to desktop-preview. Tests run against isolated synthetic profiles with a matching frozen QA engine, Playwright and OBSERVER_PYTHON pointing to the isolated Python environment. Preserve all presentation guards.

### Emergency shortcut activation · High impact if reproduced

Run tests/backend-ui.cjs:63–67 while running. Click Clear output, wait for the first request, navigate to Settings and inject Shift+Escape. The adapted run timed out waiting for a second panic result. A real registered shortcut should request exactly one additional clear and keep listening. panic-shortcut.cjs:35–42,45–73 registers at OS level and throttles repeated triggers for 500 ms. Renderer input is insufficient evidence of global dispatch. Registration in tests/session-setup-ui.cjs:19–28 uses a different shortcut. Medium confidence in a test limitation, no verified Mac-specific bug. Test the callback with a mocked registration, then exercise a real OS shortcut against a fake presenter while focused and unfocused on Mac and Windows. Check registration state, exact result IDs and release on Stop before changing runtime behavior.

### Device list discrepancy · High impact if persistent

On the idle installed app, compare macOS input inventory to Settings. Luna observed internal and virtual inputs in macOS while the app showed none and permission was undecided. Expect available inputs or an actionable reason for absence. In repository-root desktop_settings.py:384–385 an empty inventory differs from a pending scan. The permission gate controls automatic startup separately. Cause unknown, potentially Mac-specific. Recheck after refresh and record sanitized scan state, selected device identity and authorized local-only sample outcome. Test denied permission, missing pinned devices and hotplug without fallback. Change discovery or error reporting only after reproducing the failing layer.

### Watcher suggestion enters review · Shared logic

Run tests/chapter-watcher-ui.cjs:46–63, preview the primary John 3:19 suggestion, wait past the fixture delay and choose Send. The row reached review. The assertion expects accepted, though line 59 allows either state. Repository-root desktop_suggestions.py:125–149 retains normal delivery guards and uses review on refusal or error. Confidence high in state semantics, low in the specific cause. Preserve the candidate ID and check its terminal stage, reason, cooldown and context epoch. Test both an eligible accepted send and a guarded review. Do not bypass suppression to satisfy the test.

### Outline privacy assertion · Shared logic, unresolved

Run tests/outline-ui.cjs:9–12,85 with the supplied synthetic fixture. The broad prefix assertion failed. Expect API keys to remain absent. The fixture gives its model name the same prefix as the synthetic keys, but the matching path was not captured. Low confidence in a model-name explanation. Compare exact key sentinels separately in snapshot and markup, retaining only field names. Correct the fixture if only the model matches. Escalate any reproduced credential value exposure before release.

### Session-dependent checks · Shared UI

| Check and reproduction | Observed versus expected | Likely cause and narrow regression |
|---|---|---|
| tests/new-session-ui.cjs:31–39, start then locate New session | Visible button timed out. Expect an enabled action when eligible. | src/observer.js:60,449 puts it inside More actions. High confidence in the hidden control, exact failure unproven. Finish the chooser, expand the menu and verify a new ID and a single transition. |
| tests/notes-ui.cjs:18–20, start then reject the pending item | Chooser intercepted Reject. Expect a reachable pending decision after confirmation. | Likely incomplete modal handling. Use src/operator.js:167,182, wait for dialog closure and current session before rejecting. Verify notes still contain the intended synthetic streams. |
| tests/verse-tools-ui.cjs:32–34, confirm New session after Start | Adapted run still timed out waiting for fresh callback data. Expect a current-session event before testing rejection. | Cause unknown. Match session, process and candidate IDs, then provide a deterministic synthetic callback after rotation. Original missing chooser step is established separately. |

## Additional fixture corrections

- tests/suppression-ui.cjs:7,12 needs OBSERVER_PYTHON and hardcodes 0.15.8. At 0.20.14 that version assertion is stale. The corrected probe passed. Check the artifact against the intended release version while retaining suppression assertions.
- tests/web-ui.cjs:47–48 assumes immediate listening. The adapted browser run followed the chooser and passed two-tab updates, Stop, mobile, guest and offline checks. Reuse the manual-confirmation sequence and verify no early Start.
- tests/web-electron-ui.cjs:46–51 expects immediate readiness. Luna reports success with a bounded readiness wait. Exercise both slow and ready startup, fail explicitly on terminal errors and verify the managed session remains stopped until requested.
- These are shared test paths. The first two mismatches have direct source evidence. The web startup timing explanation has moderate confidence. Passing adapted runs do not turn original failures into passes.

## Evidence limits

- The initial missing Discord SDK was a host setup issue. tests/test_vv_discord_bot.py:9–11 imports vv_discord_bot.py:57. requirements.txt:16 declares the SDK. The isolated environment passed 447 Python tests. The desktop suite passed 145 tests. These counts do not establish live service behavior.
- An undecided microphone permission pauses automatic startup by design (desktop-preview/src/session-setup.js:25). The QA override in desktop-preview/main.cjs:113–117 can report granted. Verify real authorization, enumeration and capture separately.
- Physical capture, live providers, visible VerseVIEW delivery and Intel execution remain unverified in this review.

## Additional verified QA results

Saved result files under desktop-preview/test-results showed PASS for session setup, live layout, settings and adapted recovery (36 combinations each), operator UI and packaged Malayalam suppression. These are isolated QA outcomes. They do not establish physical audio or projection. The settings and suppression fixtures need OBSERVER_PYTHON set to the interpreter with project dependencies.


## Performance evidence

The adapted desktop-preview/tests/diagnostics-ui.cjs run passed. The saved test-results/diagnostics/results.json contains 61 samples over 1,800 seconds with four Electron-tree processes throughout. Summed RSS went from 517 to 380 MiB. Successive five-minute medians were 471, 390, 383, 382, 380 and 379 MiB (rounded). No sustained upward trend appeared in this run. There were no logged page errors. The final snapshot retained 48 transcripts and 80 events, the page was ready and body width matched client width. The test exercised Stop after the run. The temporary instrumentation was removed and the QA checkout was clean.

This is a synthetic UI test. tests/control_engine.py:105–109 emits an 80-event burst and synthetic transcript updates. Its separate Python process is outside the measured Electron tree. Summed RSS can count shared memory more than once. The 1,807 attempted fixture writes (tests/diagnostics-ui.cjs:11,19) do not establish how many updates the UI processed. The report’s lock-status string is hardcoded and was excluded. No inference about live provider latency, whole-app memory leaks, long sermons or hardware capture follows from this test.


A separate combined log sampled the four Electron processes plus the Python fixture. Its 14 active samples span 781 seconds. The summed RSS range was 429.4–455.2 MiB with 101–102 thread rows and sampled CPU of 6.66–11.65% when measured. The following zero-process sample represents shutdown and was excluded. These figures cover only part of the test. No precise latency measurement was made.

## Coverage and limits for release decisions

- Luna used Node 24.19.0, npm 11.17, Python 3.13.15 and Electron 44.9.0. The Python wrapper and discovery both exercised the same 447-test suite. Do not add them together. The 145 desktop tests were separate. Static checks passed.
- The ARM64 build, 69-file package verification, extracted archive launch and isolated same-path update passed. The seven frozen smoke areas were backend, recovery, suggestions, outline, bot, sync and connections. The verifier did not catch the missing dependency. The installed dashboard opened, prepared Settings and shut down its companion on quit. An up-to-date sync indicator is not evidence of a fresh pull.
- Automated coverage included Malayalam, Hindi, English, split references, bilingual arbitration, boundaries, Scripture Read context and ONWARDS limits. Mock AI errors included 401, 402, 403, 404, 410, 429, 500, 503 and invalid JSON. No provider credit was used for the supervisor’s probe. Mock responses cannot establish live AI routing or real transcription quality.
- Luna also reported passing controls, frozen detection and restart persistence, fake sync conflict handling, and isolated relocation, upgrade and rollback. Adapted warmup checks passed after fixture corrections. A synthetic bot smoke test cannot establish live Discord connectivity.
- VerseVIEW 11 ARM64 was installed and closed when port 50010 had no listener. That observation is expected for a closed application. No public presentation or visible verse was verified. Verify command acceptance and actual projected output separately in an isolated presentation environment.
- No physical microphone test, real STT, paid AI call, live reconnection, local Ollama model, full sermon, Intel Mac, Windows binary, external monitor, Bluetooth or USB switch, sample-rate change, sleep/wake, clipboard shortcut or fresh quarantined install was verified in this investigation. Live participation and presentation isolation remain outstanding. Test these separately before operational signoff.
