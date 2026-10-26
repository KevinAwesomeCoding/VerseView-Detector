'use strict';

// Optional standalone host: npm run web -- --port=8787 [--lan].
// Electron's Remote menu uses the same server with its already-owned backend.
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { EngineFeedReader, feedDirectory } = require('./engine-feed.cjs');
const { EngineCommands } = require('./engine-commands.cjs');
const { BackendManager } = require('./backend-manager.cjs');
const { createWebApi } = require('./web-api.cjs');
const { createWebServer } = require('./web-server.cjs');

async function main() {
  const args = {};
  for (const arg of process.argv.slice(2)) {
    if (arg === '--lan') args.lan = true;
    else {
      const match = arg.match(/^--(port|profile|backend|observer)=(.+)$/);
      if (!match) throw new Error('Use --port=8787, --lan, --profile=PATH, --backend=PATH or --observer=PATH');
      args[match[1]] = match[2];
    }
  }
  const port = args.port === undefined ? 8787 : Number(args.port);
  if (!Number.isInteger(port) || port < 0 || port > 65535) throw new Error('Port must be between 0 and 65535');
  const appData = process.platform === 'darwin' ? path.join(os.homedir(), 'Library', 'Application Support')
    : process.platform === 'win32' ? process.env.APPDATA : path.join(os.homedir(), '.config');
  if (!appData) throw new Error('Application data directory is unavailable');
  // A separate profile avoids competing with the desktop app's profile lock.
  const profile = path.resolve(args.profile || path.join(appData, 'VerseView Remote', 'Backend'));
  const external = args.observer ? path.resolve(args.observer) : feedDirectory({ platform: process.platform, appData, home: os.homedir() });
  let backendRoot = path.join(__dirname, 'backend-unavailable');
  if (args.backend) backendRoot = path.resolve(args.backend);
  else {
    // Pick the newest compatible native build, rather than a latest.txt that
    // may refer to a Windows/Intel cross-build on this computer.
    const directory = path.join(__dirname, 'backend-build');
    try {
      for (const entry of fs.readdirSync(directory).sort().reverse()) {
        const candidate = path.join(directory, entry, 'backend');
        try {
          const manifest = JSON.parse(fs.readFileSync(path.join(candidate, 'backend-manifest.json'), 'utf8'));
          if (manifest.platform === process.platform && manifest.arch === process.arch) { backendRoot = candidate; break; }
        } catch { /* Not a compatible backend directory. */ }
      }
    } catch { /* Observer-only mode remains available. */ }
  }
  const observer = new EngineFeedReader({ directory: external });
  const commands = new EngineCommands(observer);
  const manager = new BackendManager({ root: backendRoot, profile, sourceProfile: path.dirname(external) });
  const launchBackend = async () => {
    const result = await manager.launch();
    if (result.status === 'ready') {
      observer.stop(); observer.directory = path.join(profile, 'Observer'); observer.selected = null;
      observer.selectedOwner = null; observer.cache.clear(); observer.signature = ''; observer.start();
      for (let attempt = 0; attempt < 30; attempt++) {
        const snapshot = await observer.poll(), owned = snapshot.sources.find(item => item.pid === result.pid);
        if (owned) { await observer.select(owned.session_id); break; }
        await new Promise(resolve => setTimeout(resolve, 100));
      }
    }
    return result;
  };
  const api = createWebApi({ observer, commands, manager, launchBackend, version: require('./package.json').version });
  const server = await createWebServer({ api, port, lan: args.lan === true });
  observer.start();
  console.log('VerseView Remote is ready. Open this private pairing link:');
  for (const url of server.urls) console.log(url);
  if (args.lan) console.log('LAN sharing is enabled. Keep pairing links private; use only a trusted private network. HTTP is not encrypted.');
  console.log('Microphone and VerseVIEW output run on this host. Listening starts only when requested. Ctrl+C stops the server and its owned backend.');
  let stopping = false;
  const shutdown = async () => {
    if (stopping) return;
    stopping = true;
    // Retain the process and browser controls if graceful backend cleanup fails.
    try { await manager.close(); }
    catch { stopping = false; console.error('Backend is still stopping. The server remains open for cleanup. Try Ctrl+C again.'); return; }
    observer.stop(); await server.close();
  };
  process.on('SIGINT', shutdown); process.on('SIGTERM', shutdown);
}

if (require.main === module) main().catch(error => { console.error(error.message); process.exitCode = 1; });
module.exports = { main };
