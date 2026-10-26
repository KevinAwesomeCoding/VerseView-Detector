'use strict';
const test = require('node:test'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), os = require('node:os'), crypto = require('node:crypto');
const http = require('node:http');
const { createWebServer } = require('../web-server.cjs');
const { createWebApi } = require('../web-api.cjs');
const { EngineCommands } = require('../engine-commands.cjs');

async function fixture(t, options = {}) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'vv-web-'));
  const sessionId = 'a'.repeat(32), controlId = 'b'.repeat(32), revision = 'c'.repeat(32);
  const snapshot = { connection: 'connected', sources: [], session: { session_id: sessionId, pid: 123,
    host: { managed: true }, updated_at: new Date().toISOString(),
    control: { id: controlId, state: 'stopped', actions: ['start', 'save_settings', 'connection_action', 'list_sessions'],
      pending: [], results: [], settings: { revision }, notes: null } } };
  const inbox = path.join(directory, `control-123-${controlId}`); fs.mkdirSync(inbox);
  const reader = { directory, poll: async () => snapshot };
  const manager = { profile: directory, state: { status: 'ready', pid: 123, owned: true }, close: async () => ({ status: 'available' }) };
  const commands = new EngineCommands(reader);
  const api = createWebApi({ observer: reader, commands, manager, version: 'test', launchBackend: async () => manager.state });
  const server = await createWebServer({ api, port: 0, interval: 30, ...options });
  t.after(async () => { await server.close(); fs.rmSync(directory, { recursive: true, force: true }); });
  const url = new URL(server.urls[0]), origin = url.origin, token = url.hash.slice(6);
  const pair = async () => {
    const res = await fetch(origin + '/auth', { method: 'POST', headers: { Origin: origin, 'Content-Type': 'application/json' }, body: JSON.stringify({ token }) });
    assert.equal(res.status, 200);
    return { cookie: res.headers.get('set-cookie').split(';')[0], csrf: (await res.json()).csrf };
  };
  const auth = await pair();
  const rpc = (method, args = [], headers = {}) => fetch(origin + '/api', { method: 'POST', headers: {
    Origin: origin, Cookie: auth.cookie, 'X-VerseView-CSRF': auth.csrf, 'Content-Type': 'application/json', ...headers
  }, body: JSON.stringify({ method, args }) });
  return { directory, snapshot, manager, server, origin, token, auth, pair, rpc, inbox, sessionId, revision };
}

test('served dashboard reuses source UI and installs browser bridge without changing Electron CSP', async t => {
  const f = await fixture(t), res = await fetch(f.origin), html = await res.text();
  assert.equal(res.status, 200); assert.match(html, /VerseView Remote/);
  assert.ok(html.indexOf('web-bridge.js') < html.indexOf('src="desktop.js"'));
  assert.match(html, /connect-src 'self'/); assert.match(res.headers.get('content-security-policy'), /frame-ancestors 'none'/);
  assert.equal(res.headers.get('cache-control'), 'no-store');
  assert.match(fs.readFileSync(path.join(__dirname, '../src/index.html'), 'utf8'), /connect-src 'none'/);
  assert.equal((await fetch(f.origin + '/main.cjs')).status, 404);
  assert.equal((await fetch(f.origin + '/%2e%2e%2fpackage.json')).status, 404);
});

test('pairing, cookies, CSRF, origin and host checks protect every command', async t => {
  const f = await fixture(t);
  assert.equal((await fetch(f.origin + '/session')).status, 401);
  assert.equal((await fetch(f.origin + '/events')).status, 401);
  assert.equal((await f.rpc('startEngine', [f.sessionId], { Cookie: '' })).status, 401);
  assert.equal((await f.rpc('startEngine', [f.sessionId], { 'X-VerseView-CSRF': '' })).status, 401);
  assert.equal((await f.rpc('startEngine', [f.sessionId], { Origin: 'https://evil.example' })).status, 403);
  assert.equal((await f.rpc('startEngine', [f.sessionId], { 'Sec-Fetch-Site': 'cross-site' })).status, 403);
  const hostStatus = await new Promise((resolve, reject) => {
    const req = http.get(f.origin + '/', { headers: { Host: 'evil.example:' + f.server.port } }, res => { res.resume(); resolve(res.statusCode); });
    req.on('error', reject);
  });
  assert.equal(hostStatus, 403); assert.equal(fs.readdirSync(f.inbox).length, 0);
  const pair = await fetch(f.origin + '/auth', { method: 'POST', headers: { Origin: f.origin, 'Content-Type': 'application/json' }, body: JSON.stringify({ token: 'é'.repeat(64) }) });
  assert.equal(pair.status, 401);
  const session = await fetch(f.origin + '/session', { headers: { Cookie: f.auth.cookie } });
  assert.equal((await session.json()).csrf, f.auth.csrf);
});

test('authenticated browser commands use the existing exact session and revision guards', async t => {
  const f = await fixture(t);
  let res = await f.rpc('startEngine', [f.sessionId]); assert.equal(res.status, 200);
  const command = (await res.json()).result;
  assert.equal(command.outcome, 'submitted');
  const packet = JSON.parse(fs.readFileSync(path.join(f.inbox, `command-${command.id}.json`)));
  assert.equal(packet.session_id, f.sessionId); assert.equal(packet.action, 'start');
  f.snapshot.connection = 'stale'; assert.equal((await f.rpc('stopEngine', [f.sessionId])).status, 400);
  f.snapshot.connection = 'connected';
  assert.equal((await f.rpc('startEngine', ['d'.repeat(32)])).status, 400);
  assert.equal((await f.rpc('saveSettings', [f.sessionId, 'd'.repeat(32), { language: 'English' }])).status, 400);
  assert.equal((await f.rpc('resolveCandidate', [f.sessionId, 'missing', 'yes'])).status, 400);
  assert.equal((await f.rpc('operator', [f.sessionId, 'list_sessions', { page: 0 }])).status, 200);
  assert.equal((await f.rpc('operator', [f.sessionId, 'shell', {}])).status, 400);
  assert.equal((await f.rpc('constructor')).status, 400);
  assert.equal((await f.rpc('__proto__')).status, 400);
  assert.equal(fs.readdirSync(f.inbox).length, 2);
});

test('SSE returns full large snapshots and updates without replaying commands', async t => {
  const f = await fixture(t);
  f.snapshot.session.large = 'മലയാളം '.repeat(18000);
  const controller = new AbortController();
  const res = await fetch(f.origin + '/events', { headers: { Cookie: f.auth.cookie }, signal: controller.signal });
  assert.match(res.headers.get('content-type'), /text\/event-stream/);
  const stream = res.body.getReader(), decoder = new TextDecoder(); let buffer = '';
  async function event() {
    while (!buffer.includes('\n\n')) { const chunk = await stream.read(); assert.equal(chunk.done, false); buffer += decoder.decode(chunk.value, { stream: true }); }
    const end = buffer.indexOf('\n\n'), text = buffer.slice(0, end); buffer = buffer.slice(end + 2);
    return text.startsWith('event: state') ? JSON.parse(text.split('\ndata: ')[1]) : event();
  }
  try {
    assert.equal((await event()).observer.session.large, f.snapshot.session.large);
    f.snapshot.connection = 'stale';
    let next; do { next = await event(); } while (next.observer.connection !== 'stale');
    assert.equal(next.observer.connection, 'stale'); assert.equal(fs.readdirSync(f.inbox).length, 0);
  } finally { controller.abort(); await stream.cancel().catch(() => {}); }
});

test('browser can display a suppressed reference only while its exact candidate is current', async t => {
  const f = await fixture(t), candidate = 'e'.repeat(24);
  f.snapshot.session.control.state = 'running';
  f.snapshot.session.control.actions.push('display_suppressed');
  f.snapshot.session.delivery_events = [{ candidate_id: candidate, reference: 'John 3:16', outcome: 'SUPPRESSED' }];
  const response = await f.rpc('operator', [f.sessionId, 'display_suppressed', { candidate_id: candidate, reference: 'John 3:16' }]);
  assert.equal(response.status, 200);
  const result = (await response.json()).result;
  const command = JSON.parse(fs.readFileSync(path.join(f.inbox, `command-${result.id}.json`)));
  assert.equal(command.action, 'display_suppressed'); assert.equal(command.reference, 'John 3:16');
  assert.equal((await f.rpc('operator', [f.sessionId, 'display_suppressed', { candidate_id: candidate, reference: 'John 3:17' }])).status, 400);
  f.snapshot.session.delivery_events[0].outcome = 'COMMAND_ACCEPTED';
  assert.equal((await f.rpc('operator', [f.sessionId, 'display_suppressed', { candidate_id: candidate, reference: 'John 3:16' }])).status, 400);
  assert.equal(fs.readdirSync(f.inbox).length, 1);
});

test('browser downloads verify packet bytes and ownership; imported content is staged privately', async t => {
  const f = await fixture(t), id = 'd'.repeat(32), data = Buffer.from('മലയാളം\nCaptured transcript');
  fs.mkdirSync(path.join(f.directory, 'Exports'));
  fs.writeFileSync(path.join(f.directory, 'Exports', id + '.txt'), data);
  f.snapshot.session.control.notes = { export: { id, name: 'VerseView-transcript.txt', kind: 'transcript', source_id: 'e'.repeat(32), sha256: crypto.createHash('sha256').update(data).digest('hex') } };
  let res = await f.rpc('exportSession', [f.sessionId, id]);
  assert.equal(res.status, 200); const result = (await res.json()).result;
  assert.deepEqual(Buffer.from(result.download.base64, 'base64'), data); assert.equal(result.path, undefined);
  fs.writeFileSync(path.join(f.directory, 'Exports', id + '.txt'), 'tampered');
  assert.equal((await f.rpc('exportSession', [f.sessionId, id])).status, 400);
  res = await f.rpc('profileTransfer', [f.sessionId, f.revision, 'settings', false, '{"language":"English"}']);
  assert.equal(res.status, 200);
  const submission = (await res.json()).result;
  const command = JSON.parse(fs.readFileSync(path.join(f.inbox, `command-${submission.id}.json`)));
  const attachment = path.join(f.directory, 'Imports', command.attachment_id + '.json');
  assert.equal(JSON.parse(fs.readFileSync(attachment)).text, '{"language":"English"}');
  if (process.platform !== 'win32') assert.equal(fs.statSync(attachment).mode & 0o777, 0o600);
  assert.equal((await f.rpc('profileTransfer', [f.sessionId, f.revision, 'gcp', false, '{}'])).status, 400);
  assert.equal((await f.rpc('profileTransfer', [f.sessionId, 'e'.repeat(32), 'settings', false, '{}'])).status, 400);
});

test('oversized and non-JSON requests are rejected before dispatch', async t => {
  const f = await fixture(t);
  assert.equal((await f.rpc('operator', [f.sessionId, 'connection_action', { text: 'x'.repeat(2 * 1024 * 1024) }])).status, 413);
  assert.equal((await f.rpc('startEngine', [f.sessionId], { 'Content-Type': 'text/plain' })).status, 415);
  assert.equal(fs.readdirSync(f.inbox).length, 0);
});

test('valid JSON uploads near their original byte limit survive RPC escaping', async t => {
  const f = await fixture(t), text = '{}\n' + '\n'.repeat(480 * 1024);
  assert.ok(Buffer.byteLength(text) < 512 * 1024);
  assert.equal((await f.rpc('profileTransfer', [f.sessionId, f.revision, 'settings', false, text])).status, 200);
  assert.equal((await f.rpc('profileTransfer', [f.sessionId, f.revision, 'settings', false, ' '.repeat(512 * 1024 + 1)])).status, 400);
});

test('LAN sharing is explicit and pairs through an advertised interface', async t => {
  const f = await fixture(t, { lan: true });
  assert.equal(f.server.lan, true);
  if (f.server.urls.length < 2) return;
  const url = new URL(f.server.urls[1]);
  const res = await fetch(url.origin + '/auth', { method: 'POST', headers: { Origin: url.origin, 'Content-Type': 'application/json' }, body: JSON.stringify({ token: f.token }), signal: AbortSignal.timeout(5000) });
  assert.equal(res.status, 200);
  const cookie = res.headers.get('set-cookie').split(';')[0];
  assert.equal((await fetch(url.origin + '/session', { headers: { Cookie: cookie } })).status, 200);
});
