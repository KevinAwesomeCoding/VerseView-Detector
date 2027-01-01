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
  const elements = [];
  let refresh;
  const document = {
    addEventListener: (name, callback) => { listeners[name] = callback; },
    createElement: () => {
      const element = {
        callbacks: {}, disabled: false, hidden: false, setAttribute() {},
        addEventListener(name, callback) { this.callbacks[name] = callback; },
        textContent: '', className: '', append() {}, after() {}
      };
      elements.push(element);
      return element;
    },
    getElementById: () => ({ after() {} }),
    querySelectorAll: selector => controls.filter(button =>
      selector.includes(`[data-operator="${button.dataset.operator}"]`))
  };
  const window = { __TAURI_INTERNALS__: { invoke }, setInterval: callback => { refresh = callback; } };
  vm.runInNewContext(adapter, {
    window, document, localStorage: { getItem: () => null, setItem() {} },
    MutationObserver: class { observe() {} }, Date, Promise, Error, Set, JSON
  });
  return { api: window.verseviewDesktop, listeners, elements, refresh: () => refresh?.() };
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
    if (command === 'backend_state') return { status: backendReady ? 'ready' : 'available', owned: backendReady, verification: true, pid: backendReady ? 4321 : null, launchGeneration: 1, message: 'QA state' };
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
  controls[1].disabled = true;
  const { api, refresh, listeners } = nativeFixture(invoke, controls);
  await refresh();
  listeners.DOMContentLoaded();
  assert.equal(controls[0].disabled, false);
  assert.equal(controls[1].disabled, true, 'selection and pending renderer restrictions are preserved');
  assert.equal(controls[2].disabled, false, 'dialog dismissal remains available without a backend command');
  const envelope = await api.observer();
  assert.equal(envelope.connection, 'connected');
  assert.equal(envelope.session.pid, 4321);
  assert.deepEqual(JSON.parse(JSON.stringify(await api.transcriptPage(observed.session_id, 0))), {
    rows: [], more: false, available: false,
    message: 'Full transcript history is unavailable in the isolated Tauri QA host.'
  });
  await assert.rejects(api.transcriptPage('d'.repeat(32), 0), /session changed/);
  feedError = true;
  await refresh();
  assert.equal((await api.observer()).connection, 'reconnecting', 'a transient snapshot read failure pauses controls while the same owned child remains ready');
  feedError = false;
  await refresh();
  assert.equal((await api.observer()).connection, 'connected', 'periodic polling recovers without a manual observer request');
  const started = await api.startEngine(observed.session_id);
  assert.deepEqual({ action: started.action, outcome: started.outcome, id: started.id },
    { action: 'start', outcome: 'submitted', id: 'c'.repeat(32) });
  assert.equal((await api.stopEngine(observed.session_id)).outcome, 'submitted');
  assert.equal((await api.clearOutput(observed.session_id)).action, 'panic');
  assert.equal((await api.operator(observed.session_id, 'new_session')).action, 'new_session');
  assert.equal((await api.saveSettings(observed.session_id, 'd'.repeat(32), {
    mic_device_key: '0123456789abcdef0123456789abcdef', language: 'en', stt_engine: 'deepgram'
  })).action, 'save_settings');
  assert.equal((await api.saveSettings(observed.session_id, 'e'.repeat(32), {
    mic_device_key: '0123456789abcdef0123456789abcdef', dual_stt_enabled: true,
    secondary_language: 'ml', secondary_stt_engine: 'sarvam'
  })).action, 'save_settings');
  assert.equal((await api.editOutline(observed.session_id, 'e'.repeat(32), 'Synthetic QA notes')).action, 'edit_outline');
  assert.deepEqual(sent.map(row => row.args.action), ['start', 'stop', 'panic', 'new_session', 'save_settings', 'save_settings', 'edit_outline']);
  assert.deepEqual(sent[4].args.payload.changes, {
    mic_device_key: '0123456789abcdef0123456789abcdef', language: 'en', stt_engine: 'deepgram'
  });
  assert.deepEqual(sent[5].args.payload.changes, {
    mic_device_key: '0123456789abcdef0123456789abcdef', dual_stt_enabled: true,
    secondary_language: 'ml', secondary_stt_engine: 'sarvam'
  });
  assert.equal(sent[0].args.sessionId, observed.session_id);
  assert.equal(sent[0].args.controlId, observed.control.id);
  await assert.rejects(api.startEngine('d'.repeat(32)), /session or action changed/i);
  await assert.rejects(api.saveSettings(observed.session_id, 'd'.repeat(32), { groq_api_key: 'synthetic' }), /not exposed/);
  backendReady = false;
  await refresh();
  const disconnected = await api.observer();
  assert.equal(disconnected.connection, 'unavailable');
  assert.equal(disconnected.session, null, 'a stale native session cannot fall back to fixture content');
});

test('native refresh polls never overlap while host IPC is delayed', async () => {
  let release;
  let backendCalls = 0;
  const observed = {
    pid: 4322, origin: 'engine', engine_state: 'stopped', host: { verification: true },
    session_id: 'f'.repeat(32), control: { id: 'e'.repeat(32), actions: ['start'] }
  };
  const invoke = async command => {
    if (command === 'observer_snapshot') return observed;
    if (command === 'backend_state') {
      backendCalls += 1;
      return new Promise(resolve => { release = () => resolve({ status: 'ready', owned: true, verification: true, pid: 4322, launchGeneration: 1 }); });
    }
    throw new Error(`unexpected command ${command}`);
  };
  const { refresh } = nativeFixture(invoke);
  const first = refresh();
  const second = refresh();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(backendCalls, 1);
  release();
  await Promise.all([first, second]);
  assert.equal(backendCalls, 1);
});

test('native refresh checks ownership before reading a session and stale submissions fail closed', async () => {
  let backendReady = true;
  let observerCalls = 0;
  let submissionCalls = 0;
  const observed = {
    pid: 4323, origin: 'engine', engine_state: 'stopped', host: { verification: true },
    session_id: '1'.repeat(32), control: { id: '2'.repeat(32), actions: ['start'] }
  };
  const invoke = async command => {
    if (command === 'backend_state') return {
      status: backendReady ? 'ready' : 'failed', owned: backendReady, verification: true,
      pid: 4323, launchGeneration: 1,
      message: backendReady ? 'QA ready' : 'QA exited before acknowledgement.'
    };
    if (command === 'observer_snapshot') { observerCalls += 1; return observed; }
    if (command === 'submit_engine_action') {
      submissionCalls += 1;
      backendReady = false;
      throw new Error('Verification backend exited; command not staged.');
    }
    throw new Error(`unexpected command ${command}`);
  };
  const { api, refresh } = nativeFixture(invoke);
  await refresh();
  assert.equal(observerCalls, 1);
  await assert.rejects(api.startEngine(observed.session_id), /exited; command not staged/);
  assert.equal(submissionCalls, 1);
  const observerCallsBeforeDeadRefresh = observerCalls;
  await refresh();
  assert.equal(observerCalls, observerCallsBeforeDeadRefresh, 'a dead child is never queried for a potentially stale observer snapshot');
  const current = await api.observer();
  assert.equal(current.connection, 'unavailable');
  assert.equal(current.session, null);
});

test('native periodic polling recovers from a missing snapshot only for the same owned generation', async () => {
  let returnMissingSnapshot = true;
  let observerCalls = 0;
  let backend = { status: 'ready', owned: true, verification: true, pid: 4324, launchGeneration: 1, message: 'QA ready' };
  const observed = {
    pid: 4324, origin: 'engine', engine_state: 'stopped', host: { verification: true },
    session_id: '3'.repeat(32), control: { id: '4'.repeat(32), actions: ['start'] }
  };
  const invoke = async command => {
    if (command === 'backend_state') return backend;
    if (command === 'observer_snapshot') {
      observerCalls += 1;
      if (returnMissingSnapshot) { returnMissingSnapshot = false; return null; }
      return observed;
    }
    throw new Error(`unexpected command ${command}`);
  };
  const { api, refresh } = nativeFixture(invoke);
  const published = [];
  api.onObserverChanged(value => published.push(value));

  await refresh();
  assert.equal(observerCalls, 1);
  assert.equal(published.length, 0, 'first-launch transient read does not publish fixture data as native');
  await refresh();
  assert.equal(observerCalls, 2, 'same ready backend signature still retries the observer read');
  assert.equal(published.at(-1).session.session_id, observed.session_id);

  returnMissingSnapshot = true;
  await refresh();
  assert.equal(published.at(-1).connection, 'reconnecting');
  assert.equal(published.at(-1).session.session_id, observed.session_id, 'only stale display context is retained; the shared renderer disables actions');
  assert.equal(published.at(-1).companionInstance, '4324:1');
  await refresh();
  assert.equal(observerCalls, 4, 'polling alone recovers the attached native session');
  assert.equal(published.at(-1).connection, 'connected');
  assert.equal(published.at(-1).session.session_id, observed.session_id);

  returnMissingSnapshot = true;
  backend = { ...backend, pid: 7324, launchGeneration: 2 };
  await refresh();
  assert.equal(published.at(-1).connection, 'unavailable', 'a replacement child cannot inherit the prior child continuity');
  assert.equal(published.at(-1).session, null);
});

test('native snapshot read errors pause controls and recover only while the same child remains ready', async () => {
  let invalid = false;
  let childReady = true;
  const observed = {
    pid: 4326, origin: 'engine', engine_state: 'stopped', host: { verification: true },
    session_id: '7'.repeat(32), control: { id: '8'.repeat(32), actions: ['start'] }
  };
  const invoke = async command => {
    if (command === 'backend_state') return { status: childReady ? 'ready' : 'failed', owned: childReady, verification: true, pid: childReady ? 4326 : null, launchGeneration: 3, message: 'QA state' };
    if (command === 'observer_snapshot') {
      if (invalid) throw new Error('snapshot failed validation');
      return observed;
    }
    throw new Error(`unexpected command ${command}`);
  };
  const { api, refresh } = nativeFixture(invoke);
  const published = [];
  api.onObserverChanged(value => published.push(value));
  await refresh();
  invalid = true;
  await refresh();
  assert.equal(published.at(-1).connection, 'reconnecting');
  assert.equal(published.at(-1).session.session_id, observed.session_id);
  invalid = false;
  await refresh();
  assert.equal(published.at(-1).connection, 'connected');
  invalid = true;
  await refresh();
  assert.equal(published.at(-1).connection, 'reconnecting');
  childReady = false;
  await refresh();
  assert.equal(published.at(-1).connection, 'unavailable');
  assert.equal(published.at(-1).session, null, 'ownership loss clears stale continuity');
});

test('QA launch and cleanup buttons follow the latest owned backend state', async () => {
  let backend = { status: 'available', owned: false, verification: true, pid: null, launchGeneration: 0, message: 'Stopped' };
  const observed = {
    pid: 4325, origin: 'engine', engine_state: 'stopped', host: { verification: true },
    session_id: '5'.repeat(32), control: { id: '6'.repeat(32), actions: ['start'] }
  };
  const invoke = async command => {
    if (command === 'backend_state') return backend;
    if (command === 'observer_snapshot') return observed;
    if (command === 'launch_backend') {
      backend = { status: 'ready', owned: true, verification: true, pid: 4325, launchGeneration: 1, message: 'Ready' };
      return backend;
    }
    if (command === 'close_backend') {
      backend = { status: 'available', owned: false, verification: true, pid: null, launchGeneration: 1, message: 'Closed cleanly' };
      return backend;
    }
    throw new Error(`unexpected command ${command}`);
  };
  const { api, listeners, elements, refresh } = nativeFixture(invoke);
  await refresh();
  listeners.DOMContentLoaded();
  const launch = elements.find(element => element.textContent === 'Launch isolated Python QA companion');
  const close = elements.find(element => element.textContent === 'Stop QA companion');
  assert.ok(launch && close);
  await launch.callbacks.click();
  assert.equal(launch.disabled, true, 'finally must not re-enable launch while the child is ready and owned');
  assert.equal(close.hidden, false);
  await close.callbacks.click();
  assert.equal(launch.disabled, false, 'launch becomes available after verified cleanup');
  assert.equal(close.hidden, true);
  assert.equal((await api.backendState()).owned, false);
});
