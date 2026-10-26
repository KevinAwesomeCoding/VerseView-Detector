# VerseView Remote

The browser dashboard uses the same HTML, styles, themes and screen modules as
the desktop app. An authenticated local HTTP API replaces the Electron preload;
server-sent events (SSE) deliver live state. The existing Python engine still
owns microphone input, provider credentials and guarded VerseVIEW delivery.
The browser's microphone is not used.

## Use with the desktop app

Restart the development app (`npm start` in `desktop-preview`) after updating
the source. In the application menu choose **Remote → Open browser dashboard**.
The app starts a loopback server on port 8787 and opens its private pairing link.
It shares the desktop app's existing backend, profile, selected session and
controls. Starting the web server does not start recognition.

Choose **Remote → Share dashboard on local network** for another device. The
app displays links using this computer's IPv4 addresses. Open one on a phone,
tablet or another computer on the same network. Changing between local-only and
LAN modes restarts the server and invalidates previous pairing. Stop access
with **Remote → Stop browser server**, or quit the app. Closing a browser tab
does not stop the engine.

These changes are in source; an already-installed desktop release must be
rebuilt/upgraded before it has the Remote menu. The new server modules are
included in the desktop packaging allowlist.

## Run without the Electron window

From the repository root:

```sh
npm --prefix desktop-preview run web
```

Open the pairing link printed in the terminal. Local-only is the default;
`http://127.0.0.1:8787` without the link asks for pairing. A link is a private
access credential. After pairing it is removed from the address bar; the
browser retains an HttpOnly, SameSite cookie for that server session.

To allow other devices on your trusted private network:

```sh
npm --prefix desktop-preview run web -- --lan
```

Options use `--name=value`:

```sh
npm --prefix desktop-preview run web -- --port=8788
npm --prefix desktop-preview run web -- --backend=/absolute/path/to/native/backend
npm --prefix desktop-preview run web -- --observer=/absolute/path/to/Observer
npm --prefix desktop-preview run web -- --profile=/absolute/path/to/private/Backend
```

The standalone host finds the newest compatible native build in
`desktop-preview/backend-build`, if one exists. Without one, it can observe an
already-running detector that exports its observer feed. An external detector
must explicitly support desktop control for commands to be available. The
standalone host cannot launch a Python engine unless a compatible native build
is supplied; it reports a launch failure rather than starting an arbitrary
executable.

Standalone uses its own `VerseView Remote/Backend` application-data profile
instead of the desktop app's profile. Existing legacy detector settings are
copied once when the backend is first prepared. Configure this host with
**Settings → Prepare settings** before starting recognition. To control the
desktop app's exact current session and settings, use its Remote menu.

Ctrl+C gracefully closes the standalone host's owned backend and server. A
backend cleanup timeout keeps the process open for cleanup. An observed
external engine remains owned by the application that launched it.

## Browser behavior

- Live dashboard, history, full transcripts, saved sessions, verse tools,
  approvals, settings, connection tools, notes, outline editing, recovery,
  integrations and themes use the existing frontend and command validation.
- Several tabs/devices see the same selected backend session. Session or
  settings changes can invalidate another operator's action; stale revisions
  must be refreshed. A command submission is not a delivery confirmation.
- Settings/Google JSON imports use the browser file picker. Captured exports
  download to the browser; check downloads to confirm they were saved.
  Include credentials only when explicitly requested in the existing UI.
- Outline display opens a separate browser window on the viewing device.
  Allow popups when prompted. Native monitor placement remains in the desktop
  app. Closing the dashboard closes its outline preview.
- Always-on-top, native glass, desktop updates and automatic startup are
  desktop features. Browser themes use their solid fallback. Opening or
  reloading a browser never claims the desktop auto-start preference.
- Shift+Escape clears presentation while the browser tab has focus. The saved
  global shortcut applies to the desktop app, not a standalone web host.
- Loss of connection marks the dashboard unavailable. Live state reconnects
  automatically; operator commands are never automatically replayed. Restarting
  the server requires its new pairing link.

The local server is not a public internet service. LAN mode uses unencrypted
HTTP and is intended for a trusted private network. It has no public hosting,
TLS certificate provisioning, reverse proxy support or router port forwarding.
Local-only mode listens on `127.0.0.1`; LAN mode is explicitly enabled. The server
requires pairing and CSRF credentials for commands, checks Host and Origin,
bounds requests and connections, and serves only dashboard assets. Credentials
remain write-only except an explicitly requested settings export.

## Verification

```sh
npm --prefix desktop-preview run check
npm --prefix desktop-preview test
```

The web tests exercise pairing, origin/host/CSRF rejection, the real command
writer's session/revision guards, large SSE updates, protected downloads, bounded
private imports and request limits. The existing native export/import tests
continue to exercise file dialogs and destination handling.

For browser acceptance, use an existing Playwright/browser installation and a
compatible native companion. The test forces an isolated temporary QA profile
with mocked microphone, speech providers and presentation:

```sh
PLAYWRIGHT_MODULE=/path/to/playwright \
WEB_TEST_BROWSER=/path/to/chrome \
VV_WEB_VERIFY_BACKEND=/path/to/native/backend \
node desktop-preview/tests/web-ui.cjs
```

`WEB_TEST_BROWSER` is optional if Playwright's Chromium is installed. The test
checks pairing, explicit backend preparation, start/live speech/stop, shared
tabs, settings persistence, mobile width, guest pairing and disconnect state.
Screenshots are saved under `desktop-preview/test-results/`. Actual phone/tablet
LAN access, physical microphones, real provider services and Windows browser
behavior require testing on those devices.

The desktop menu integration also has a smoke test:

```sh
PLAYWRIGHT_MODULE=/path/to/playwright node desktop-preview/tests/web-electron-ui.cjs
```

It uses a separate QA desktop profile and intercepts external browser opening.
It checks native preload isolation, the shared backend state, server reuse,
stop, restart and invalidation of old pairing. It uses an ephemeral port in its
isolated QA instance, leaving an existing localhost server running. Set
`PREVIEW_EXECUTABLE` to test the rebuilt native app instead of development source.
