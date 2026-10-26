'use strict';

const http = require('node:http');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const { randomBytes, timingSafeEqual } = require('node:crypto');

// A 512 KB JSON upload can double in size when its quotes/newlines are escaped
// inside the RPC envelope. The import boundary separately checks original bytes.
const MAX_REQUEST = 2 * 1024 * 1024;
const mime = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8', '.png': 'image/png', '.ico': 'image/x-icon', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
const equal = (a, b) => typeof a === 'string' && Buffer.byteLength(a) === Buffer.byteLength(b) && timingSafeEqual(Buffer.from(a), Buffer.from(b));
const fail = (status, message) => Object.assign(new Error(message), { status });

async function createWebServer({ api, port = 8787, lan = false, root = path.join(__dirname, 'src'), interval = 750 }) {
  const token = randomBytes(32).toString('hex'), csrf = randomBytes(32).toString('hex');
  const sessions = new Map(), clients = new Set(), attempts = new Map();
  const addresses = lan ? Object.values(os.networkInterfaces()).flat().filter(x => x?.family === 'IPv4' && !x.internal).map(x => x.address) : [];
  const hosts = new Set(['127.0.0.1', 'localhost', ...addresses]);
  let originPort, timer, polling = false, last = '', closed = false;
  const security = {
    'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
    'Cross-Origin-Resource-Policy': 'same-origin', 'X-Frame-Options': 'DENY',
    'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
    'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
  };
  function json(res, status, value, headers = {}) {
    res.writeHead(status, { ...security, 'Content-Type': 'application/json; charset=utf-8', ...headers });
    res.end(JSON.stringify(value));
  }
  async function body(req) {
    if (!/^application\/json(?:;|$)/i.test(req.headers['content-type'] || '')) throw fail(415, 'JSON required');
    const chunks = []; let length = 0;
    for await (const chunk of req) {
      length += chunk.length;
      if (length > MAX_REQUEST) throw fail(413, 'Request exceeds its limit');
      chunks.push(chunk);
    }
    try { return JSON.parse(Buffer.concat(chunks).toString('utf8')); }
    catch { throw fail(400, 'Invalid JSON request'); }
  }
  async function state() {
    const [observer, backend, outline, shortcut] = await Promise.all([
      api.observer(), api.backendState(), api.outlineOutputState(), api.panicShortcutStatus()
    ]);
    return { observer, backend, outline, shortcut };
  }
  async function tick() {
    if (polling || !clients.size || closed) return;
    polling = true;
    try {
      const value = JSON.stringify(await state());
      if (value !== last) { last = value; for (const res of clients) send(res, value); }
    } catch { for (const res of clients) res.destroy(); }
    finally { polling = false; }
  }
  function send(res, value) {
    // Drop slow clients; EventSource reconnects with a complete current snapshot.
    if (res.writableLength > 4 * 1024 * 1024) { res.destroy(); return; }
    res.write(`event: state\ndata: ${value}\n\n`);
  }
  const server = http.createServer(async (req, res) => {
    try {
      const host = req.headers.host || '', origin = `http://${host}`;
      const url = new URL(req.url, origin);
      if (!hosts.has(url.hostname) || url.port !== String(originPort) || url.host !== host || !req.url.startsWith('/') || req.url.startsWith('//')) throw fail(403, 'Unrecognized host');
      if (req.headers.origin && req.headers.origin !== origin) throw fail(403, 'Cross-origin request rejected');
      if (req.headers['sec-fetch-site'] && !['same-origin', 'none'].includes(req.headers['sec-fetch-site'])) throw fail(403, 'Cross-site request rejected');
      if (url.search) throw fail(400, 'Query parameters are not supported');
      if (req.method === 'POST' && req.headers.origin !== origin) throw fail(403, 'Same-origin request required');
      const cookieName = `vv_remote_${originPort}`;
      const cookie = (req.headers.cookie || '').split(';').map(x => x.trim()).find(x => x.startsWith(cookieName + '='))?.slice(cookieName.length + 1);
      const session = sessions.get(cookie);
      if (url.pathname === '/auth' && req.method === 'POST') {
        const address = req.socket.remoteAddress, now = Date.now();
        for (const [key, value] of attempts) if (value.until < now) attempts.delete(key);
        const attempt = attempts.get(address) || { count: 0, until: now + 60000 };
        if (++attempt.count > 20) throw fail(429, 'Too many pairing attempts. Try again in a minute.');
        attempts.set(address, attempt);
        const value = await body(req);
        if (!equal(value?.token, token)) throw fail(401, 'Open the pairing link from the host computer');
        if (session) { json(res, 200, { csrf }); return; }
        if (sessions.size >= 64) throw fail(429, 'Too many paired browsers. Restart the browser server to reset pairing.');
        const id = randomBytes(32).toString('hex');
        sessions.set(id, { active: 0, streams: 0 });
        json(res, 200, { csrf }, { 'Set-Cookie': `${cookieName}=${id}; HttpOnly; SameSite=Strict; Path=/` }); return;
      }
      if (url.pathname === '/session' && req.method === 'GET') {
        if (!session) throw fail(401, 'Pair this browser using the link from the host computer');
        json(res, 200, { csrf }); return;
      }
      if (url.pathname === '/api' && req.method === 'POST') {
        if (!session || !equal(req.headers['x-verseview-csrf'], csrf)) throw fail(401, 'Browser pairing expired. Open the host pairing link again.');
        if (session.active >= 8) throw fail(429, 'Too many requests in progress');
        session.active++;
        try {
          const value = await body(req);
          if (!value || typeof value.method !== 'string' || !Object.hasOwn(api, value.method) || !Array.isArray(value.args) || value.args.length > 5) throw fail(400, 'Unknown dashboard operation');
          const result = await api[value.method](...value.args);
          json(res, 200, { result: result ?? null });
          void tick();
        } finally { session.active--; }
        return;
      }
      if (url.pathname === '/events' && req.method === 'GET') {
        if (!session) throw fail(401, 'Pair this browser first');
        if (session.streams >= 8 || clients.size >= 64) throw fail(429, 'Too many live connections');
        session.streams++;
        res.writeHead(200, { ...security, 'Content-Type': 'text/event-stream', 'Connection': 'keep-alive', 'X-Accel-Buffering': 'no' });
        clients.add(res);
        res.once('close', () => { clients.delete(res); session.streams--; });
        send(res, JSON.stringify(await state()));
        return;
      }
      if (!['GET', 'HEAD'].includes(req.method)) throw fail(405, 'Method not allowed');
      if (url.pathname === '/api' || url.pathname === '/auth') throw fail(405, 'Method not allowed');
      let relative;
      try { relative = decodeURIComponent(url.pathname === '/' ? '/index.html' : url.pathname).slice(1); }
      catch { throw fail(400, 'Invalid path'); }
      if (!relative || relative.split('/').some(part => !part || part.startsWith('.')) || relative.includes('\\') || relative.includes('\0')) throw fail(404, 'Not found');
      const file = path.resolve(root, relative), extension = path.extname(file);
      if (!file.startsWith(path.resolve(root) + path.sep) || !mime[extension]) throw fail(404, 'Not found');
      const real = await fs.realpath(file);
      if (!real.startsWith(await fs.realpath(root) + path.sep)) throw fail(404, 'Not found');
      let data = await fs.readFile(file);
      if (relative === 'index.html') {
        // Electron retains its offline CSP and preload. Only the served copy
        // loads the HTTP bridge before the existing frontend scripts.
        data = Buffer.from(data.toString('utf8').replace("connect-src 'none'", "connect-src 'self'")
          .replace('<title>VerseView Detector</title>', '<title>VerseView Remote</title>')
          .replace('<script defer src="desktop.js">', '<script defer src="web-bridge.js"></script>\n  <script defer src="desktop.js">')
          .replace('<link rel="stylesheet" href="desktop.css">', '<link rel="stylesheet" href="desktop.css">\n  <link rel="stylesheet" href="web.css">'));
      }
      res.writeHead(200, { ...security, 'Content-Type': mime[extension], 'Content-Length': data.length });
      res.end(req.method === 'HEAD' ? undefined : data);
    } catch (error) {
      if (res.headersSent) { res.destroy(); return; }
      const status = error.status || (['ENOENT', 'ENOTDIR', 'EISDIR'].includes(error.code) ? 404 : 400);
      json(res, status, { error: error.code ? (status === 404 ? 'Not found' : 'Dashboard operation could not complete') : error.message || 'Dashboard operation failed' });
    }
  });
  server.requestTimeout = 15000;
  server.headersTimeout = 10000;
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port, lan ? '0.0.0.0' : '127.0.0.1', resolve);
  });
  originPort = server.address().port;
  let beats = 0;
  timer = setInterval(() => { void tick(); if (++beats % 20 === 0) for (const client of clients) client.write(': heartbeat\n\n'); }, interval);
  timer.unref();
  const urls = ['127.0.0.1', ...addresses].map(address => `http://${address}:${originPort}/#pair=${token}`);
  return { port: originPort, urls, lan, async close() {
    closed = true; clearInterval(timer);
    for (const client of clients) client.end();
    sessions.clear(); attempts.clear();
    await new Promise(resolve => { server.close(resolve); server.closeIdleConnections(); });
  } };
}

module.exports = { createWebServer };
