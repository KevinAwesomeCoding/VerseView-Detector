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

function nativeFixture(invoke) {
  const listeners = {};
  let refresh;
  const document = {
    addEventListener: (name, callback) => { listeners[name] = callback; },
    createElement: () => ({ setAttribute() {}, textContent: '', className: '', append() {} }),
    getElementById: () => ({ after() {} }),
    querySelectorAll: () => []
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
  await assert.rejects(api.startEngine(snapshot.session.session_id), /isolated, read-only/);
  await assert.rejects(api.saveSettings(snapshot.session.session_id, 'fixture-settings-1', {}), /isolated, read-only/);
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
  await assert.rejects(api.operator(snapshot.session.session_id, 'resume_saved'), /isolated, read-only/);
  await assert.rejects(api.openOutlineOutput(snapshot.session.session_id, 'windowed'), /isolated, read-only/);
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
    session_id: 'a'.repeat(32), control: { id: 'b'.repeat(32), actions: ['start', 'stop', 'panic'] }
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
      sent.push({ command, args }); return 'c'.repeat(32);
    }
    throw new Error(`unexpected command ${command}`);
  };
  const { api, refresh } = nativeFixture(invoke);
  await refresh();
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
  assert.deepEqual(sent.map(row => row.args.action), ['start', 'stop', 'panic']);
  assert.equal(sent[0].args.sessionId, observed.session_id);
  assert.equal(sent[0].args.controlId, observed.control.id);
  await assert.rejects(api.startEngine('d'.repeat(32)), /no longer authorized/);
  backendReady = false;
  await refresh();
  assert.equal((await api.observer()).session.origin, 'tauri-fixture');
});
