'use strict';
const { _electron } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict'), fs = require('node:fs'), os = require('node:os'), path = require('node:path');

(async () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'vv-web-electron-'));
  const sourceProfile = path.join(directory, 'source'); fs.mkdirSync(sourceProfile);
  fs.writeFileSync(path.join(sourceProfile, 'settings.json'), JSON.stringify({ language: 'English', stt_engine: 'deepgram',
    mic_index: 0, dual_stt_enabled: false, deepgram_api_key: 'ISOLATED-WEB-TEST-KEY', manual_confirm: false,
    llm_enabled: false, auto_start: true, auto_save_notes: false, remote_url: 'http://127.0.0.1:50010/control.html' }));
  const tag = `web-${Date.now()}`;
  let application, profile;
  try {
    application = await _electron.launch({ executablePath: process.env.PREVIEW_EXECUTABLE || require('electron'),
      args: process.env.PREVIEW_EXECUTABLE ? [] : [path.resolve(__dirname, '..')],
      env: { ...process.env, VV_PREVIEW_TEST_PROFILE: '1', VV_PREVIEW_TEST_PROFILE_TAG: tag, VV_OBSERVER_TEST_DIRECTORY: directory,
        VV_REMOTE_TEST_PORT: '0', VV_BACKEND_VERIFY: '1', VV_BACKEND_SOURCE_PROFILE: sourceProfile } });
    const page = await application.firstWindow(); const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.waitForFunction(() => window.previewShell?.getEnvironment().platform !== 'browser');
    profile = await application.evaluate(({ app }) => app.getPath('userData'));
    const open = () => application.evaluate(async ({ Menu, shell }) => {
      const menu = Menu.getApplicationMenu().items.find(x => x.label === 'Remote');
      return new Promise(resolve => {
        shell.openExternal = async url => resolve(url);
        menu.submenu.items.find(x => x.label === 'Open browser dashboard').click();
      });
    });
    const url = await open(); assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/#pair=[a-f0-9]{64}$/);
    assert.equal(await open(), url, 'reopening does not restart the server or rotate pairing');
    const origin = new URL(url).origin;
    const html = await (await fetch(origin)).text(); assert.match(html, /web-bridge.js/);
    const desktop = await page.content(); assert.doesNotMatch(desktop, /web-bridge.js/);
    assert.equal(await page.evaluate(() => window.verseviewDesktop.isBrowser), undefined);
    assert.equal((await page.evaluate(() => window.previewShell.getBackend())).owned, false);
    const res = await fetch(origin + '/auth', { method: 'POST', headers: { Origin: origin, 'Content-Type': 'application/json' }, body: JSON.stringify({ token: new URL(url).hash.slice(6) }) });
    assert.equal(res.status, 200);
    const cookie = res.headers.get('set-cookie').split(';')[0], { csrf } = await res.json();
    const rpc = async (method, args = []) => {
      const result = await fetch(origin + '/api', { method: 'POST', headers: { Origin: origin, Cookie: cookie,
        'X-VerseView-CSRF': csrf, 'Content-Type': 'application/json' }, body: JSON.stringify({ method, args }) });
      const value = await result.json(); assert.equal(result.status, 200, value.error); return value.result;
    };
    const state = await fetch(origin + '/api', { method: 'POST', headers: { Origin: origin, Cookie: cookie, 'X-VerseView-CSRF': csrf, 'Content-Type': 'application/json' }, body: JSON.stringify({ method: 'backendState', args: [] }) });
    assert.deepEqual((await state.json()).result, await page.evaluate(() => window.verseviewDesktop.backendState()));
    if (process.env.PREVIEW_EXECUTABLE) {
      assert.equal((await page.evaluate(() => window.verseviewDesktop.environment())).packaged, true);
      const ready = await rpc('launchBackend'); assert.equal(ready.status, 'ready'); assert.equal(ready.verification, true);
      await page.waitForFunction(() => window.previewShell.getObserver().connection === 'connected');
      const before = await rpc('observer'); assert.equal(before.session.control.state, 'stopped');
      assert.equal(before.session.transcripts.length, 0, 'copied auto-start must stay stopped');
      await rpc('startEngine', [before.session.session_id]);
      await page.waitForFunction(() => window.previewShell.getObserver().session?.control.state === 'running'
        && window.previewShell.getObserver().session.transcripts.length > 0, null, { timeout: 30000 });
      const running = await rpc('observer'); assert.equal(running.session.control.state, 'running');
      assert.equal(JSON.stringify(running).includes('ISOLATED-WEB-TEST-KEY'), false);
      await rpc('stopEngine', [running.session.session_id]);
      await page.waitForFunction(() => window.previewShell.getObserver().session?.control.state === 'stopped', null, { timeout: 30000 });
      await rpc('closeBackend');
      console.log('PASS: Packaged Remote API launches its bundled verification backend, remains stopped until explicit Start, shares mock speech with the native UI, and stops/closes cleanly.');
    }
    await application.evaluate(({ Menu }) => { Menu.getApplicationMenu().items.find(x => x.label === 'Remote').submenu.items.find(x => x.label === 'Stop browser server').click(); });
    let stopped = false;
    for (let attempt = 0; attempt < 20 && !stopped; attempt++) {
      try { await fetch(origin); await new Promise(resolve => setTimeout(resolve, 50)); }
      catch { stopped = true; }
    }
    assert.equal(stopped, true);
    const replacement = await open(); assert.notEqual(replacement, url);
    assert.equal((await fetch(new URL(replacement).origin + '/session', { headers: { Cookie: cookie } })).status, 401);
    assert.deepEqual(errors, []);
    console.log('PASS: Desktop retains native preload/offline CSP; Remote menu opens and reuses the shared host, stops access, and rotates pairing after restart.');
  } finally {
    await application?.close();
    if (profile?.endsWith(path.sep + tag)) fs.rmSync(profile, { recursive: true, force: true });
    fs.rmSync(directory, { recursive: true, force: true });
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
