(() => {
  'use strict';
  if (window.verseviewDesktop) return;
  const root = document.getElementById('verseview-prototype');
  root.dataset.runtime = 'browser';
  const appName = document.querySelector('.preview-app-name');
  appName.textContent = 'VerseView Remote';
  const hostLabel = document.createElement('span'); hostLabel.textContent = 'Audio on host computer'; appName.append(hostLabel);
  const listeners = new Map(), cached = new Map();
  let csrf, source, popup, outputSession, outputControl, dialog, resolvePairing;
  let observer = { connection: 'waiting', sources: [], session: null }, connected = false;
  const subscribe = (name, callback) => {
    if (!listeners.has(name)) listeners.set(name, new Set());
    listeners.get(name).add(callback);
    return () => listeners.get(name).delete(callback);
  };
  const publish = (name, value) => {
    const signature = JSON.stringify(value);
    if (cached.get(name) === signature) return;
    cached.set(name, signature);
    for (const callback of listeners.get(name) || []) callback(value);
  };
  const banner = document.createElement('div');
  banner.id = 'web-connection'; banner.setAttribute('role', 'status'); banner.hidden = true;
  document.getElementById('preview-titlebar').after(banner);
  function disconnected() {
    connected = false;
    banner.textContent = 'Connection lost. Controls are unavailable until the host reconnects. No commands are retried automatically.';
    banner.hidden = false;
    publish('observer', { ...observer, connection: 'unavailable', message: 'Browser connection to the host is unavailable.' });
    updateOutline();
  }
  async function jsonFetch(url, options = {}) {
    const res = await fetch(url, { ...options, credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(40000) });
    const data = await res.json();
    if (!res.ok) {
      if (res.status === 401) { disconnected(); void requestPairing(data.error); }
      throw new Error(data.error || 'The host could not complete this request');
    }
    return data;
  }
  function pairingToken(value) {
    try { return new URL(value).hash.match(/(?:^#|&)pair=([a-f0-9]{64})(?:&|$)/)?.[1] || value.trim(); }
    catch { return value.trim(); }
  }
  async function pair(token) {
    const res = await fetch('/auth', { method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token }), signal: AbortSignal.timeout(10000) });
    const value = await res.json();
    if (!res.ok) throw new Error(value.error || 'Pairing failed');
    csrf = value.csrf;
  }
  function requestPairing(message = 'Open the pairing link from the VerseView host computer, or paste it below.') {
    if (dialog?.open) return;
    source?.close();
    if (!dialog) {
      dialog = document.createElement('dialog'); dialog.className = 'web-pairing';
      dialog.setAttribute('aria-labelledby', 'web-pairing-title');
      dialog.innerHTML = '<form><h1 id="web-pairing-title">Connect to VerseView</h1><p role="status"></p><label>Pairing link or code<input name="pairing" type="password" autocomplete="off" required autofocus></label><button type="submit">Connect</button></form>';
      root.append(dialog);
      dialog.addEventListener('cancel', event => event.preventDefault());
      dialog.querySelector('form').addEventListener('submit', async event => {
        event.preventDefault();
        const input = dialog.querySelector('input'), button = dialog.querySelector('button');
        button.disabled = true;
        try {
          await pair(pairingToken(input.value)); input.value = ''; dialog.close();
          resolvePairing?.(); resolvePairing = null; connect();
        } catch (error) { dialog.querySelector('p').textContent = error.message; }
        finally { button.disabled = false; }
      });
    }
    dialog.querySelector('p').textContent = message; dialog.showModal();
  }
  function updateOutline() {
    if (!popup || popup.closed) return;
    const text = popup.document.getElementById('outline-text'), session = observer.session;
    if (!text) return;
    const valid = connected && observer.connection === 'connected' && session?.session_id === outputSession && session?.control?.id === outputControl;
    text.textContent = valid ? session.control.outline?.text || '' : 'Outline unavailable. Reconnect and reopen the display.';
  }
  function connect() {
    source?.close();
    source = new EventSource('/events');
    source.addEventListener('state', event => {
      const value = JSON.parse(event.data);
      connected = true; banner.hidden = true; observer = value.observer;
      publish('observer', value.observer); publish('backend', value.backend);
      publish('outline', { open: !!popup && !popup.closed, displays: [], message: 'Opens a separate browser window on this device.' }); publish('shortcut', value.shortcut);
      updateOutline();
    });
    source.onerror = () => {
      disconnected();
      // A restarted server invalidates pairing; network failures leave the
      // stream to reconnect. Neither path repeats an operator command.
      fetch('/session', { credentials: 'same-origin', cache: 'no-store' }).then(res => {
        if (res.status === 401) requestPairing('The host restarted. Open its new pairing link to reconnect.');
      }).catch(() => {});
    };
  }
  const ready = (async () => {
    const token = location.hash.match(/(?:^#|&)pair=([a-f0-9]{64})(?:&|$)/)?.[1];
    if (location.hash) history.replaceState(null, '', location.pathname);
    try {
      if (token) await pair(token);
      else csrf = (await jsonFetch('/session')).csrf;
      connect();
    } catch (error) {
      await new Promise(resolve => { resolvePairing = resolve; requestPairing(error.message); });
    }
  })();
  async function invoke(method, ...args) {
    await ready;
    let value;
    try {
      value = (await jsonFetch('/api', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-VerseView-CSRF': csrf },
        body: JSON.stringify({ method, args }) })).result;
    } catch (error) {
      if (error.name === 'TypeError' || error.name === 'TimeoutError') disconnected();
      throw error;
    }
    if (value?.download) {
      const bytes = Uint8Array.from(atob(value.download.base64), c => c.charCodeAt(0));
      const url = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
      const a = document.createElement('a'); a.href = url; a.download = value.download.name.replace(/[\\/]/g, '_');
      document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 60000);
      return { status: 'download', message: value.message };
    }
    return value;
  }
  function chooseFile() {
    return new Promise(resolve => {
      const input = document.createElement('input'); input.type = 'file'; input.accept = '.json,application/json'; input.hidden = true;
      input.addEventListener('change', () => { const file = input.files[0]; input.remove(); resolve(file); }, { once: true });
      input.addEventListener('cancel', () => { input.remove(); resolve(null); }, { once: true });
      document.body.append(input); input.click();
    });
  }
  const api = {};
  for (const method of ['environment', 'observer', 'selectObserver', 'transcriptPage', 'backendState', 'launchBackend',
    'closeBackend', 'startEngine', 'stopEngine', 'clearOutput', 'resolveCandidate', 'saveSettings', 'recoverSession',
    'sendSuggestion', 'editOutline', 'botControl', 'pullSettings', 'operator', 'exportSession', 'panicShortcutStatus']) {
    api[method] = (...args) => invoke(method, ...args);
  }
  Object.assign(api, {
    isBrowser: true,
    setTheme: async theme => ({ mode: 'solid', theme, reason: 'Browser appearance' }),
    updateState: async () => ({ phase: 'unavailable' }),
    checkUpdate: async () => ({ phase: 'unavailable' }),
    applyUpdate: async () => { throw new Error('Update VerseView on the host computer'); },
    openReleases: async () => { window.open('https://github.com/KevinAwesomeCoding/VerseView-Detector/releases', '_blank', 'noopener'); },
    windowState: async () => ({ alwaysOnTop: false }),
    setAlwaysOnTop: async () => { throw new Error('Always on top requires the desktop app'); },
    startup: async () => ({ enabled: false, pending: false, claimed: false, permission: 'unknown' }),
    openBackendFolder: async () => { throw new Error('Open the backend folder on the host computer'); },
    profileTransfer: async (sessionId, revision, kind, includeCredentials) => {
      if (kind === 'export') return invoke('profileTransfer', sessionId, revision, kind, includeCredentials);
      const file = await chooseFile();
      if (!file) return { status: 'cancelled', message: 'Import cancelled.' };
      if (file.size > 512 * 1024) throw new Error('Choose a JSON file under 512 KB');
      return invoke('profileTransfer', sessionId, revision, kind, includeCredentials, await file.text());
    },
    outlineOutputState: async () => ({ open: !!popup && !popup.closed, displays: [], message: 'Opens a separate browser window on this device.' }),
    openOutlineOutput: async (sessionId, target) => {
      if (!connected || observer.connection !== 'connected' || observer.session?.session_id !== sessionId || target !== 'windowed') throw new Error('Outline session unavailable');
      popup = window.open('/outline-display.html', 'verseview-outline', 'popup,width=800,height=600');
      if (!popup) throw new Error('Allow popups to open the outline display');
      outputSession = sessionId; outputControl = observer.session.control.id;
      popup.addEventListener('load', updateOutline, { once: true });
      const value = await api.outlineOutputState(); publish('outline', value); return value;
    },
    closeOutlineOutput: async () => { popup?.close(); popup = null; const value = await api.outlineOutputState(); publish('outline', value); return value; },
    onUpdateChanged: callback => subscribe('update', callback),
    onBackendChanged: callback => subscribe('backend', callback),
    onObserverChanged: callback => subscribe('observer', callback),
    onAppearanceChanged: callback => subscribe('appearance', callback),
    onPanicShortcutChanged: callback => subscribe('shortcut', callback),
    onOutlineOutputChanged: callback => subscribe('outline', callback)
  });
  window.verseviewDesktop = Object.freeze(api);
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || !event.shiftKey || event.repeat || !connected || observer.connection !== 'connected' || !observer.session?.control?.actions.includes('panic')) return;
    event.preventDefault(); api.clearOutput(observer.session.session_id).catch(() => {});
  });
  window.addEventListener('pagehide', () => { source?.close(); popup?.close(); });
  window.addEventListener('pageshow', event => { if (event.persisted && csrf) connect(); });
})();
