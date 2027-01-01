'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const adapter = fs.readFileSync(path.join(__dirname, '../public/tauri-fixture-adapter.js'), 'utf8');

function fixture() {
  const listeners = {};
  const storage = new Map();
  const document = {
    addEventListener: (name, callback) => { listeners[name] = callback; },
    createElement: () => ({ setAttribute() {}, textContent: '', className: '' }),
    getElementById: () => ({ after() {} }),
    querySelectorAll: () => []
  };
  const window = {};
  vm.runInNewContext(adapter, {
    window, document, localStorage: { getItem: key => storage.get(key) || null, setItem: (key, value) => storage.set(key, value) },
    MutationObserver: class { observe() {} }, Date, Promise, Error, Set, JSON
  });
  return { api: window.verseviewDesktop, listeners, storage };
}

function nativeFixture(invoke, controls = []) {
  const listeners = {};
  let refresh;
  const document = {
    addEventListener: (name, callback) => { listeners[name] = callback; },
    createElement: () => ({ setAttribute() {}, addEventListener() {}, textContent: '', className: '', append() {}, after() {} }),
    getElementById: () => ({ after() {} }),
    querySelectorAll: selector => controls.filter(button =>
      selector.includes(`[data-operator="${button.dataset.operator}"]`))
  };
  const window = { __TAURI_INTERNALS__: { invoke }, setInterval: callback => { refresh = callback; } };
  vm.runInNewContext(adapter, {
    window, document, localStorage: { getItem: () => null, setItem() {} },
    MutationObserver: class { observe() {} }, Date, Promise, Error, Set, JSON
  });
  return { api: window.verseviewDesktop, listeners, refresh: () => refresh?.() };
}

test('fixture adapter exposes only synthetic observer data and read-only session browsing', async () => {
  const { api } = fixture();
  const snapshot = await api.observer();
  assert.equal(snapshot.session.origin, 'tauri-fixture');
  assert.equal(snapshot.session.transcripts.length, 2);
  assert.match(snapshot.session.transcripts[1].text, /ദൈവം/);
  assert.equal(snapshot.session.control.actions.includes('start'), false);
  assert.equal(snapshot.session.control.settings.values.deepgram_api_key, undefined);
  await assert.rejects(api.startEngine(snapshot.session.session_id), /read-only Tauri fixture/);
  await assert.rejects(api.saveSettings(snapshot.session.session_id, 'fixture-settings-1', {}), /read-only Tauri fixture/);
});

test('fixture adapter returns dated previews and rejects resume or external commands', async () => {
  const { api } = fixture();
  const snapshot = await api.observer();
  await api.operator(snapshot.session.session_id, 'list_sessions', { page: 0 });
  assert.equal(snapshot.session.control.operator.library.rows.length, 2);
  const selected = snapshot.session.control.operator.library.rows[0];
  await api.operator(snapshot.session.session_id, 'preview_session', { record_id: selected.id, page: 0 });
  assert.equal(snapshot.session.control.operator.library.selected.resumable, false);
  assert.equal(snapshot.session.control.operator.library.selected.references[0], 'John 3:16');
  await assert.rejects(api.operator(snapshot.session.session_id, 'resume_saved'), /read-only Tauri fixture/);
  await assert.rejects(api.openOutlineOutput(snapshot.session.session_id, 'windowed'), /read-only Tauri fixture/);
});

test('fixture adapter keeps production updater and credential methods unavailable', async () => {
  const { api } = fixture();
  assert.equal((await api.environment()).packaged, false);
  assert.equal((await api.checkUpdate()).phase, 'unavailable');
  await assert.rejects(api.profileTransfer('session', 'revision', 'export', true, 'not-a-secret'), /unavailable/);
  await assert.rejects(api.botControl('session', 'start_bot'), /unavailable/);
});

test('native QA bridge requires a ready companion and submits only current guarded actions', async () => {
  const sent = [];
  let backendReady = true;
  let feedError = false;
  const observed = {
    pid: 4321, origin: 'engine', engine_state: 'stopped', host: { verification: true },
    session_id: 'a'.repeat(32), control: { id: 'b'.repeat(32), actions: [
      'start', 'stop', 'panic', 'new_session', 'resume_saved', 'list_sessions', 'save_settings', 'edit_outline'
    ] }
  };
  const invoke = async (command, args) => {
    if (command === 'backend_state') return { status: backendReady ? 'ready' : 'available', owned: backendReady, verification: true, message: 'QA state' };
    if (command === 'observer_snapshot') {
      if (feedError) throw new Error('stale');
      return backendReady ? observed : null;
    }
    if (command === 'submit_engine_action') {
      if (args.sessionId !== observed.session_id || args.controlId !== observed.control.id || !observed.control.actions.includes(args.action)) {
        throw new Error('Session changed or action is no longer authorized.');
      }
      if (args.action === 'save_settings' && Object.keys(args.payload.changes).some(key => key.includes('api_key') || key === 'cloud_settings')) {
        throw new Error('Credential settings are not exposed by the QA bridge.');
      }
      sent.push({ command, args }); return 'c'.repeat(32);
    }
    throw new Error(`unexpected command ${command}`);
  };
  const controls = ['new-listen', 'resume-listen', 'close'].map(operator => ({
    dataset: { operator }, disabled: false, title: '', attributes: {},
    hasAttribute: () => false, setAttribute(name, value) { this.attributes[name] = value; }
  }));
  const { api, refresh, listeners } = nativeFixture(invoke, controls);
  await refresh();
  listeners.DOMContentLoaded();
  assert.equal(controls[0].disabled, false);
  assert.equal(controls[1].disabled, false);
  assert.equal(controls[2].disabled, false, 'dialog dismissal remains available without a backend command');
  const envelope = await api.observer();
  assert.equal(envelope.connection, 'connected');
  assert.equal(envelope.session.pid, 4321);
  feedError = true;
  await refresh();
  assert.equal((await api.observer()).connection, 'unavailable');
  feedError = false;
  await refresh();
  assert.equal(await api.startEngine(observed.session_id), 'c'.repeat(32));
  assert.equal(await api.stopEngine(observed.session_id), 'c'.repeat(32));
  assert.equal(await api.clearOutput(observed.session_id), 'c'.repeat(32));
  await api.operator(observed.session_id, 'new_session');
  await api.saveSettings(observed.session_id, 'd'.repeat(32), { dual_stt_enabled: true });
  await api.editOutline(observed.session_id, 'e'.repeat(32), 'Synthetic QA notes');
  assert.deepEqual(sent.map(row => row.args.action), ['start', 'stop', 'panic', 'new_session', 'save_settings', 'edit_outline']);
  assert.equal(sent[0].args.sessionId, observed.session_id);
  assert.equal(sent[0].args.controlId, observed.control.id);
  await assert.rejects(api.startEngine('d'.repeat(32)), /no longer authorized/);
  await assert.rejects(api.saveSettings(observed.session_id, 'd'.repeat(32), { groq_api_key: 'synthetic' }), /not exposed/);
  backendReady = false;
  await refresh();
  assert.equal((await api.observer()).session.origin, 'tauri-fixture');
});
