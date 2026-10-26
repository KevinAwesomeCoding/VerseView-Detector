'use strict';
// Browser acceptance against an explicitly supplied isolated native backend.
// Uses its mock audio/providers/presentation, never live microphone or delivery.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict'), fs = require('node:fs'), os = require('node:os'), path = require('node:path');
const { BackendManager } = require('../backend-manager.cjs');
const { EngineFeedReader } = require('../engine-feed.cjs');
const { EngineCommands } = require('../engine-commands.cjs');
const { createWebApi } = require('../web-api.cjs');
const { createWebServer } = require('../web-server.cjs');

(async () => {
  if (!process.env.VV_WEB_VERIFY_BACKEND) throw new Error('Set VV_WEB_VERIFY_BACKEND to a compatible native backend directory');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'vv-web-ui-'));
  const profile = path.join(directory, 'QA', 'Backend'), source = path.join(directory, 'source'); fs.mkdirSync(source);
  fs.writeFileSync(path.join(source, 'settings.json'), JSON.stringify({ language: 'English', stt_engine: 'deepgram',
    mic_index: 0, dual_stt_enabled: false, deepgram_api_key: 'WEB-UI-PRIVATE-KEY', manual_confirm: true,
    llm_enabled: false, auto_start: true, remote_url: 'http://127.0.0.1:50010/control.html' }));
  const manager = new BackendManager({ root: path.resolve(process.env.VV_WEB_VERIFY_BACKEND), profile, sourceProfile: source, verification: true });
  const observer = new EngineFeedReader({ directory: path.join(profile, 'Observer') }), commands = new EngineCommands(observer);
  const api = createWebApi({ observer, commands, manager, version: 'web-test', launchBackend: async () => {
    const result = await manager.launch(); await observer.poll(); return result;
  } });
  let browser, server, page;
  const errors = [], checks = [], output = path.join(__dirname, '../test-results'); fs.mkdirSync(output, { recursive: true });
  try {
    server = await createWebServer({ api, port: 0 }); observer.start();
    browser = await chromium.launch({ headless: true, ...(process.env.WEB_TEST_BROWSER ? { executablePath: process.env.WEB_TEST_BROWSER } : {}) });
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
    page = await context.newPage(); page.on('pageerror', error => errors.push(error.message));
    await page.goto(server.urls[0]);
    await page.waitForFunction(() => window.previewShell?.getEnvironment().platform === 'browser');
    await page.waitForFunction(() => !location.hash && window.previewShell?.getBackend().status === 'available');
    assert.equal(await page.locator('dialog.web-pairing').count(), 0);
    assert.equal(await page.evaluate(() => window.previewShell.getObserver().session), null);
    checks.push('Pairing link authenticates, disappears from URL, and does not start recognition');
    await page.getByRole('button', { name: 'Settings', exact: true }).filter({ visible: true }).click();
    await page.getByRole('button', { name: 'Prepare settings', exact: true }).click();
    await page.waitForFunction(() => window.previewShell.getBackend().status === 'ready', null, { timeout: 30000 });
    await page.waitForFunction(() => window.previewShell.getObserver().connection === 'connected');
    assert.equal(await page.evaluate(() => window.previewShell.getObserver().session.control.state), 'stopped');
    assert.equal((await page.content()).includes('WEB-UI-PRIVATE-KEY'), false);
    assert.equal(await page.locator('[data-startup-enabled]').isVisible(), false);
    checks.push('Settings prepares isolated native backend; copied auto-start stays stopped and keys stay private');
    await page.getByRole('button', { name: 'Live', exact: true }).filter({ visible: true }).click();
    assert.equal(await page.locator('[data-operator="pin"]').isVisible(), false);
    await page.getByRole('button', { name: 'Start listening', exact: true }).click();
    await page.waitForFunction(() => window.previewShell.getObserver().session?.control.state === 'running', null, { timeout: 30000 });
    await page.waitForFunction(() => window.previewShell.getObserver().session.transcripts.length > 0);
    await page.screenshot({ path: path.join(output, 'web-live.png'), fullPage: true });
    checks.push('Browser Start reaches real guarded backend; mock speech arrives over SSE');
    const second = await context.newPage(); await second.goto(new URL(server.urls[0]).origin);
    await second.waitForFunction(() => window.previewShell?.getObserver().session?.control.state === 'running');
    checks.push('Second tab reuses paired session and sees live shared backend');
    await page.getByRole('button', { name: 'Stop listening', exact: true }).click();
    await second.waitForFunction(() => window.previewShell.getObserver().session.control.state === 'stopped', null, { timeout: 30000 });
    await page.getByRole('button', { name: 'Settings', exact: true }).filter({ visible: true }).click();
    await page.locator('[data-detector-setting="bible_translation"]').selectOption('WEB');
    await page.locator('[data-save-settings]').click();
    await page.waitForFunction(() => window.previewShell.getObserver().session.control.settings.values.bible_translation === 'WEB');
    assert.equal(JSON.parse(fs.readFileSync(path.join(profile, 'settings.json'))).bible_translation, 'web');
    checks.push('Stop propagates between tabs; browser settings save reaches only the owned QA profile');
    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: path.join(output, 'web-mobile.png'), fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    checks.push('Mobile layout fits 390px viewport');
    // A new cookie jar must pair, even on localhost.
    const guestContext = await browser.newContext(); const guest = await guestContext.newPage();
    await guest.goto(new URL(server.urls[0]).origin); await guest.locator('dialog.web-pairing[open]').waitFor();
    await guest.locator('.web-pairing input').fill(server.urls[0]); await guest.locator('.web-pairing button').click();
    await guest.waitForFunction(() => window.previewShell?.getObserver().connection === 'connected');
    checks.push('Unpaired browser blocks access and accepts an explicit pairing link');
    await guestContext.close();
    await server.close(); server = null;
    await page.locator('#web-connection:not([hidden])').waitFor();
    await page.waitForFunction(() => window.previewShell.getObserver().connection === 'unavailable');
    checks.push('Server disconnect marks controls unavailable without replaying requests');
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ result: 'PASS', checks, screenshots: ['web-live.png', 'web-mobile.png'] }, null, 2));
  } catch (error) {
    if (page && !page.isClosed()) {
      await page.screenshot({ path: path.join(output, 'web-failure.png'), fullPage: true }).catch(() => {});
      console.error(await page.evaluate(() => ({ backend: window.previewShell?.getBackend(),
        connection: window.previewShell?.getObserver().connection, notice: window.consumerFlow?.state(), errors: document.querySelector('#web-connection')?.textContent })).catch(() => ({})));
    }
    throw error;
  } finally {
    await browser?.close(); await server?.close(); observer.stop();
    await manager.close(); fs.rmSync(directory, { recursive: true, force: true });
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
