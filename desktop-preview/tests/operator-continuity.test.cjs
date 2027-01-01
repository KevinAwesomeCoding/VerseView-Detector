'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../src/operator.js'), 'utf8');
const root = { addEventListener() {} };
const window = { previewShell: {}, verseviewDesktop: {} };
const document = { getElementById: () => root, activeElement: null };
vm.runInNewContext(source, { window, document });
const tools = window.operatorTools;

function snapshot({ connection = 'connected', sessionId = 'a'.repeat(32), pid = 4324,
  controlId = 'b'.repeat(32), companionInstance = '4324:7', results = [], state = 'stopped' } = {}) {
  return { connection, companionInstance, session: { session_id: sessionId, pid,
    control: { id: controlId, state, results } } };
}

const identity = { sessionId: 'a'.repeat(32), pid: 4324, hostId: 'b'.repeat(32), companionInstance: '4324:7' };

test('Tauri reconnect continuity follows generation and PID; recovered actions still require the control ID', () => {
  assert.equal(tools.verifiedReconnect(snapshot({ connection: 'reconnecting' }), identity), true);
  assert.equal(tools.verifiedReconnect(snapshot({ connection: 'reconnecting', companionInstance: '4324:8' }), identity), false);
  assert.equal(tools.verifiedReconnect(snapshot({ connection: 'reconnecting', pid: 9999 }), identity), false);
  assert.equal(tools.verifiedReconnect(snapshot({ connection: 'reconnecting', controlId: 'c'.repeat(32) }), identity), true,
    'a control-ID transition does not change the independently verified child instance during reconnect');
  assert.equal(tools.correlatedSessionTransition(snapshot({ controlId: 'c'.repeat(32), sessionId: 'd'.repeat(32), results: [
    { id: 'new-1', action: 'new_session', outcome: 'requested' }
  ] }), { ...identity, allowNewSessionRotation: true, newSessionCommandId: 'new-1' }, 'new_session'), false,
  'a fresh snapshot with another control ID still cannot continue the transaction');
  assert.equal(tools.verifiedReconnect(snapshot({ connection: 'unavailable' }), identity), false);
});

test('new-session rollover needs the exact submitted action result under the same owner', () => {
  const commandIdentity = { ...identity, allowNewSessionRotation: true, newSessionCommandId: 'new-1' };
  const ack = { id: 'new-1', action: 'new_session', outcome: 'requested' };
  assert.equal(tools.correlatedSessionTransition(snapshot({ sessionId: 'd'.repeat(32), results: [ack] }), commandIdentity, 'new_session'), true);
  for (const result of [
    { ...ack, id: 'different' },
    { ...ack, action: 'start' },
    { ...ack, outcome: 'completed' }
  ]) {
    assert.equal(tools.correlatedSessionTransition(snapshot({ sessionId: 'd'.repeat(32), results: [result] }), commandIdentity, 'new_session'), false);
  }
  assert.equal(tools.correlatedSessionTransition(snapshot({ sessionId: 'd'.repeat(32), companionInstance: '4324:8', results: [ack] }), commandIdentity, 'new_session'), false);
});

test('a submitted session transition stays pending until its correlated result arrives', () => {
  const pending = { ...identity, allowNewSessionRotation: true, newSessionCommandId: 'new-2', newSessionOutcomePending: true };
  const changed = snapshot({ sessionId: 'd'.repeat(32) });
  assert.equal(tools.awaitingCorrelatedTransition(changed, pending, 'new_session'), true);
  assert.equal(tools.awaitingCorrelatedTransition(snapshot({ sessionId: 'd'.repeat(32), companionInstance: '4324:8' }), pending, 'new_session'), false);
  assert.equal(tools.awaitingCorrelatedTransition(snapshot({ connection: 'unavailable', sessionId: 'd'.repeat(32) }), pending, 'new_session'), false);
  assert.equal(tools.awaitingCorrelatedTransition(changed, { ...pending, newSessionOutcomePending: false }, 'new_session'), false);
  assert.equal(tools.awaitingCorrelatedTransition(snapshot({ sessionId: 'd'.repeat(32) }), { ...pending, startOutcomePending: true }, 'start'), true);
});

test('Start rollover needs its exact acknowledgement and running state', () => {
  const commandIdentity = { ...identity, allowStartRotation: true, startCommandId: 'start-1' };
  const ack = { id: 'start-1', action: 'start', outcome: 'requested' };
  assert.equal(tools.correlatedSessionTransition(snapshot({ sessionId: 'e'.repeat(32), state: 'running', results: [ack] }), commandIdentity, 'start'), true);
  assert.equal(tools.correlatedSessionTransition(snapshot({ sessionId: 'e'.repeat(32), state: 'stopped', results: [ack] }), commandIdentity, 'start'), false);
  assert.equal(tools.correlatedSessionTransition(snapshot({ sessionId: 'e'.repeat(32), state: 'running', results: [{ ...ack, id: 'wrong' }] }), commandIdentity, 'start'), false);
});
