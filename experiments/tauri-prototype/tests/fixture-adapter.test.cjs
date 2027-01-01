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
