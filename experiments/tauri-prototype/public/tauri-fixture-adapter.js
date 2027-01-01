(() => {
  'use strict';
  let fixtureError = '';
  if (typeof window.addEventListener === 'function') {
    window.addEventListener('error', event => {
      fixtureError = `${event.message || 'Renderer error'} · ${event.filename || ''}:${event.lineno || 0}`;
    });
  }

  const preferenceKey = 'verseview-desktop-preview.preferences.v1';
  try {
    const saved = JSON.parse(localStorage.getItem(preferenceKey) || '{}');
    localStorage.setItem(preferenceKey, JSON.stringify({ ...saved, developer: true, mode: 'observer' }));
  } catch {
    localStorage.setItem(preferenceKey, JSON.stringify({ developer: true, mode: 'observer' }));
  }

  const now = Date.now();
  const sessionId = '9'.repeat(32);
  const controlId = '8'.repeat(32);
  let serial = 0;
  const listeners = new Set();
  const fixtureRows = [
    { id: 'fixture-today', saved_at: new Date(now - 3600000).toISOString(), kind: 'session', reason: 'Synthetic bilingual session fixture' },
    { id: 'fixture-archive', saved_at: new Date(now - 86400000).toISOString(), kind: 'transcript', reason: 'Synthetic read-only transcript fixture' }
  ];
  const settings = {
    language: 'English', stt_engine: 'deepgram', stt_model: '', dual_stt_enabled: true,
    secondary_language: 'ml', secondary_stt_engine: 'sarvam', secondary_stt_model: '',
    mic_index: -1, mic_device_key: '', bible_translation: 'KJV', remote_url: 'http://127.0.0.1:50010/control.html',
    confidence: 0.75, auto_clear_verse_seconds: 60, desktop_panic_shortcut: 'Shift+Escape',
    desktop_transcript_display: 'original', malayalam_transliteration: false,
    smart_schedule: false, schedule_timezone: 'system', service_schedule: [],
    watcher_passive_confidence: 0.5, watcher_auto_confidence: 0.9,
    onwards_provider: 'inherit', onwards_endpoint: '', onwards_model: '', onwards_instructions: '',
    onwards_freepi_terms_reviewed: false, onwards_freepi_external_consent: false,
    onwards_freepi_use_basis: '', onwards_freepi_authorization_ref: '',
    ai4bharat_model_path: '', azure_speech_region: '', gladia_region: 'eu1', gladia_region_confirmed: true
  };
  const primary = { language: 'en', provider: 'deepgram', model: '', enabled: true };
  const secondary = { language: 'ml', provider: 'sarvam', model: '', enabled: true };
  const result = {
    id: `fixture-result-${++serial}`, action: 'list_sessions', outcome: 'completed', reason: 'Read-only synthetic session list.'
  };
  const transcript = [
    { id: 'fixture-en-1', stream: 'primary', language: 'en', text: 'For God so loved the world.', is_final: true, timestamp: new Date(now - 4000).toISOString() },
    { id: 'fixture-ml-1', stream: 'secondary', language: 'ml', text: 'ദൈവം ലോകത്തെ സ്നേഹിച്ചു.', is_final: true, timestamp: new Date(now - 2500).toISOString() }
  ];
  const delivery = [
    { candidate_id: 'fixture-candidate-1', transcript_id: 'fixture-en-1', reference: 'John 3:16', stream: 'primary', language: 'en', source: 'SYNTHETIC-FIXTURE', stage: 'command', outcome: 'COMMAND_ACCEPTED', timestamp: new Date(now - 3500).toISOString(), reason: 'Synthetic command acceptance shown for UI layout only.' }
  ];
  const session = {
    session_id: sessionId, pid: 0, origin: 'tauri-fixture', engine_state: 'stopped', host: { managed: false }, history_available: true,
    config: { bible_translation: 'KJV', streams: { primary, secondary } },
    streams: { primary: { state: 'transcript_received' }, secondary: { state: 'transcript_received' } },
    transcripts: transcript, delivery_events: delivery, connection_events: [],
    control: {
      id: controlId, state: 'stopped', actions: ['list_sessions', 'preview_session'], results: [result], pending: [],
      settings: { revision: 'fixture-settings-1', devices_revision: 'fixture-devices-1', values: { ...settings }, active_values: { ...settings },
        devices: [], devices_status: { status: 'unavailable', message: 'Fixture only · no microphone discovery or capture.' },
        audio_status: {}, apply_effects: { status: 'idle', pending: false, streams: [] } },
      recovery: { status: 'none' },
      operator: { worship: false, worship_suppressed_count: 0, emergency: false, busy: false,
        message: 'Read-only synthetic fixture · engine and delivery actions are unavailable.',
        library: { rows: [], page: 0, more: false, selected: null, message: 'Synthetic sessions appear here for layout review.' } },
      outline: { active: false, enabled: false, provider_ready: false, status: 'idle', source: 'manual', text: 'Fixture outline notes: opening, main points, and closing.', revision: 1, message: 'Synthetic notes only · save and display actions are unavailable.' },
      notes: null, sync: { status: 'idle', configured: false, message: 'No credential sync is configured in this preview.' },
      connections: {
        status: 'unavailable', message: 'No connection services are attached to this fixture.', busy: false,
        credentials: {}, local_targets: {}, gcp_configured: false, discovered: '', export: null
      },
      bot: null, verses: { history: [], last_send: null }
    }
  };
  const snapshot = { connection: 'connected', message: 'Synthetic fixture · no detector or VerseVIEW connection', sources: [], selected: sessionId, session };
  let currentSnapshot = snapshot;
  let companionReady = false;
  let previousBackend = '';
  let nativeSessionSeen = false;
  let refreshBusy = false;
  const backendListeners = new Set();
  const nativeInvoke = window.__TAURI_INTERNALS__?.invoke?.bind(window.__TAURI_INTERNALS__);
  const trace = event => nativeInvoke ? nativeInvoke('record_launch_trace', { event }).catch(() => {}) : Promise.resolve();
  const observerEnvelope = (value, companionInstance) => {
    if (!value || !/^[a-f0-9]{32}$/.test(value.session_id || '')
      || !Number.isSafeInteger(value.pid) || value.pid <= 0
      || value.host?.verification !== true
      || !/^[a-f0-9]{32}$/.test(value.control?.id || '')) return null;
    if (value.pid !== companionInstance.pid) return null;
    return {
      connection: 'connected',
      message: 'Isolated Python verification companion · fake devices/providers · no live services.',
      companionInstance: companionInstance.token,
      sources: [{ session_id: value.session_id, pid: value.pid, origin: value.origin,
        engine_state: value.engine_state || 'unknown', fresh: true }],
      selected: value.session_id,
      session: value
    };
  };
  const publish = () => { for (const callback of listeners) callback(currentSnapshot); };
  const unavailableSnapshot = message => ({ connection: 'unavailable', message, sources: [], selected: null, session: null });
  const reconnectingSnapshot = (message, companionInstance) => ({
    ...currentSnapshot,
    connection: 'reconnecting',
    companionInstance: companionInstance.token,
    message
  });
  const readyCompanionInstance = backend => {
    if (backend?.status !== 'ready' || backend?.owned !== true || backend?.verification !== true
      || !Number.isSafeInteger(backend?.pid) || backend.pid <= 0
      || !Number.isSafeInteger(backend?.launchGeneration) || backend.launchGeneration <= 0) return null;
    return { pid: backend.pid, token: `${backend.pid}:${backend.launchGeneration}` };
  };
  const transientObserverRead = (message, companionInstance) => {
    if (!nativeSessionSeen) return;
    if (nativeSessionSeen && currentSnapshot?.session
      && currentSnapshot.companionInstance === companionInstance.token
      && currentSnapshot.session.pid === companionInstance.pid) {
      void trace('observer_snapshot_missing_same_child');
      const reconnecting = reconnectingSnapshot(message, companionInstance);
      if (JSON.stringify(reconnecting) !== JSON.stringify(currentSnapshot)) {
        currentSnapshot = reconnecting;
        publish();
      }
      return;
    }
    void trace('observer_snapshot_missing_other_child');
    currentSnapshot = unavailableSnapshot(message);
    publish();
  };
  const readNativeSnapshot = async () => {
    if (!nativeInvoke) return currentSnapshot;
    let backend;
    try {
      backend = await nativeInvoke('backend_state');
    } catch {
      void trace('observer_backend_status_failed');
      companionReady = false;
      if (nativeSessionSeen) {
        currentSnapshot = unavailableSnapshot('Tauri backend status is unavailable; session controls are paused.');
        publish();
      }
      return currentSnapshot;
    }
    const signature = JSON.stringify(backend);
    if (signature !== previousBackend) {
      previousBackend = signature;
      for (const callback of backendListeners) callback(backend);
    }
    const instance = readyCompanionInstance(backend);
    companionReady = Boolean(instance);
    if (!instance) {
      void trace('observer_backend_unavailable');
      if (nativeSessionSeen) {
        currentSnapshot = unavailableSnapshot(backend?.message || 'Python verification companion is not running.');
        publish();
      }
      return currentSnapshot;
    }
    let raw;
    try {
      raw = await nativeInvoke('observer_snapshot');
    } catch {
      void trace('observer_snapshot_read_failed');
      transientObserverRead('Observer snapshot is temporarily unavailable; stale controls are disabled.', instance);
      return currentSnapshot;
    }
    if (raw === null) {
      transientObserverRead('Reconnecting to the same verification backend; stale controls are disabled.', instance);
      return currentSnapshot;
    }
    const value = observerEnvelope(raw, instance);
    if (!value) {
      companionReady = false;
      void trace('observer_snapshot_identity_mismatch');
      currentSnapshot = unavailableSnapshot('Observer snapshot did not match the current verification backend.');
      publish();
      return currentSnapshot;
    }
    void trace('observer_snapshot_valid');
    nativeSessionSeen = true;
    if (JSON.stringify(value) !== JSON.stringify(currentSnapshot)) {
      currentSnapshot = value;
      publish();
    }
    return currentSnapshot;
  };
  const refreshNative = async () => {
    if (!nativeInvoke || refreshBusy) return;
    refreshBusy = true;
    try { await readNativeSnapshot(); }
    finally { refreshBusy = false; }
  };
  const unavailable = name => Promise.reject(new Error(`${name} is unavailable in this ${nativeInvoke ? 'isolated QA session' : 'read-only Tauri fixture'}.`));
  const subscribe = callback => { listeners.add(callback); return () => listeners.delete(callback); };
  const api = {
    isFixture: true,
    environment: async () => ({ platform: 'win32', version: '0.1.0', packaged: false, buildId: 'phase9-fixture', appearance: { mode: 'solid', theme: 'glass', reason: 'Native materials are not wired in this phase.' } }),
    observer: async () => nativeInvoke ? readNativeSnapshot() : currentSnapshot,
    selectObserver: async () => currentSnapshot,
    backendState: async () => nativeInvoke ? nativeInvoke('backend_state') : ({ status: 'unavailable', owned: false, message: 'Python companion is disabled.' }),
    traceLaunch: event => nativeInvoke ? nativeInvoke('record_launch_trace', { event }) : Promise.resolve(),
    updateState: async () => ({ phase: 'unavailable' }),
    checkUpdate: async () => ({ phase: 'unavailable' }),
    setTheme: async theme => ({ mode: 'solid', theme, reason: 'Theme preview only.' }),
    windowState: async () => ({ alwaysOnTop: false }),
    onObserverChanged: subscribe,
    onBackendChanged: callback => { backendListeners.add(callback); return () => backendListeners.delete(callback); },
    onAppearanceChanged: () => () => {},
    onUpdateChanged: () => () => {},
    onPanicShortcutChanged: () => () => {},
    panicShortcutStatus: async () => ({ registered: false, available: false, message: 'Global shortcut is unavailable in this fixture.' }),
    onOutlineOutputChanged: () => () => {},
    outlineOutputState: async () => ({ open: false, displays: [], message: 'Separate native display is not connected in this fixture.' }),
    operator: async (_id, action, payload = {}) => {
      if (nativeInvoke) return submitEngineAction(_id, action, payload);
      if (_id !== sessionId) return unavailable('Session action');
      if (action === 'list_sessions') {
        session.control.operator.library = { rows: fixtureRows, page: 0, more: false, selected: null, message: 'Synthetic session fixture · no session store connected.' };
      } else if (action === 'preview_session' && fixtureRows.some(row => row.id === payload.record_id)) {
        const archived = payload.record_id === 'fixture-archive';
        session.control.operator.library = { rows: fixtureRows, page: 0, more: false,
          selected: { id: payload.record_id, revision: 'fixture-record-1', kind: archived ? 'transcript' : 'session',
            resumable: false, primary: 'For God so loved the world.', secondary: 'ദൈവം ലോകത്തെ സ്നേഹിച്ചു.',
            languages: { primary: 'en', secondary: 'ml' }, sources: { primary: 'fixture', secondary: 'fixture' },
            references: ['John 3:16'], outline: 'Synthetic outline preview.', offset: 0, more: false },
          message: 'Synthetic preview only · resume and listening are unavailable.' };
      } else return unavailable('Operator action');
      const id = `fixture-result-${++serial}`;
      session.control.results.unshift({ id, action, outcome: 'completed', reason: 'Read-only synthetic fixture data returned.' });
      publish();
      return { id };
    },
    transcriptPage: async (id, offset) => {
      if (!nativeInvoke) return { rows: transcript, more: false };
      const value = await nativeInvoke('observer_snapshot');
      if (!value || value.session_id !== id) throw new Error('Transcript session changed; no history was loaded.');
      if (!Number.isSafeInteger(offset) || offset < 0) throw new Error('Transcript page is invalid.');
      return { rows: [], more: false, available: false, message: 'Full transcript history is unavailable in the isolated Tauri QA host.' };
    },
    closeOutlineOutput: async () => ({ open: false, displays: [], message: 'No separate display was opened.' }),
    startEngine: async id => submitEngineAction(id, 'start'),
    stopEngine: async id => submitEngineAction(id, 'stop'),
    clearOutput: async id => submitEngineAction(id, 'panic'),
    resolveCandidate: () => unavailable('Candidate decision'),
    saveSettings: (id, revision, changes) => submitEngineAction(id, 'save_settings', { settings_revision: revision, changes }),
    recoverSession: (id, revision, restore) => submitEngineAction(id, restore ? 'restore_session' : 'discard_session', { recovery_revision: revision }),
    sendSuggestion: () => unavailable('Suggestion delivery'),
    editOutline: (id, revision, text) => submitEngineAction(id, 'edit_outline', { outline_revision: revision, outline_text: text }),
    botControl: () => unavailable('Discord bot controls'),
    pullSettings: () => unavailable('Credential sync'),
    startup: () => unavailable('Startup preference'),
    exportSession: () => unavailable('Session export'),
    profileTransfer: () => unavailable('Profile transfer'),
    chooseAi4BharatModel: () => unavailable('Local model picker'),
    setAlwaysOnTop: () => unavailable('Always on top'),
    openBackendFolder: () => unavailable('Backend folder'),
    launchBackend: async () => {
      if (!nativeInvoke) return unavailable('Backend launch');
      return nativeInvoke('launch_backend');
    },
    closeBackend: async () => {
      if (!nativeInvoke) return unavailable('Backend shutdown');
      return nativeInvoke('close_backend');
    },
    openOutlineOutput: () => unavailable('Outline display')
  };

  async function submitEngineAction(id, action, payload = {}) {
    if (!nativeInvoke || !companionReady) return unavailable(action);
    const backend = await nativeInvoke('backend_state');
    if (backend?.status !== 'ready' || backend?.owned !== true || backend?.verification !== true) {
      throw new Error('Python QA companion is no longer ready; no command was sent.');
    }
    const value = await nativeInvoke('observer_snapshot');
    if (!value?.control?.id || value.session_id !== id || !value.control.actions?.includes(action)) {
      throw new Error('Session or action changed; review the current Python QA state.');
    }
    const commandId = await nativeInvoke('submit_engine_action', { sessionId: id, controlId: value.control.id, action, payload });
    return { id: commandId, action, outcome: 'submitted', reason: 'Queued to the isolated Python QA companion; verify its acknowledged result.' };
  }

  window.verseviewDesktop = Object.freeze(api);
  if (nativeInvoke) window.setInterval(refreshNative, 300);
  document.addEventListener('DOMContentLoaded', () => {
    const banner = document.createElement('aside');
    banner.className = 'vv-tauri-fixture-banner';
    banner.setAttribute('role', 'status');
    banner.textContent = nativeInvoke
      ? 'TAURI PHASE 11 QA · optional isolated Python verification companion · synthetic streams only · no microphone, provider, VerseVIEW, Discord, or source profile'
      : 'TAURI UI FIXTURE · synthetic bilingual content · read only · no microphone, detector, VerseVIEW, cloud, Discord, or saved profile';
    document.getElementById('preview-titlebar')?.after(banner);
    if (fixtureError) banner.textContent += ` · Fixture error: ${fixtureError}`;
    if (nativeInvoke) {
      const controls = document.createElement('div');
      controls.className = 'vv-tauri-fixture-actions';
      const launch = document.createElement('button');
      launch.type = 'button';
      launch.className = 'vv-btn';
      launch.textContent = 'Launch isolated Python QA companion';
      const close = document.createElement('button');
      close.type = 'button';
      close.className = 'vv-btn';
      close.textContent = 'Stop QA companion';
      close.hidden = true;
      const status = document.createElement('span');
      status.className = 'vv-caption';
      status.setAttribute('role', 'status');
      controls.append(launch, close, status);
      banner.after(controls);
      let latestBackend = null;
      const updateBackendControls = value => {
        latestBackend = value;
        status.textContent = value.message;
        void trace(value.status === 'ready' ? 'renderer_status_ready' : 'renderer_status_nonready');
        close.hidden = !value.owned;
        launch.disabled = ['starting', 'ready', 'closing', 'stop_timeout'].includes(value.status);
      };
      launch.addEventListener('click', async () => {
        launch.disabled = true;
        status.textContent = 'Starting verification backend…';
        void trace('renderer_launch_click');
        void trace('renderer_invoke_begin');
        try {
          const value = await api.launchBackend();
          void trace('renderer_invoke_resolve');
          updateBackendControls(value);
          void trace('renderer_refresh_begin');
          await refreshNative();
          void trace('renderer_refresh_resolve');
        } catch (error) { void trace('renderer_invoke_reject'); status.textContent = error.message; }
        finally {
          void trace('renderer_refresh_begin');
          const actual = await api.backendState().catch(() => latestBackend);
          void trace(actual ? 'renderer_refresh_resolve' : 'renderer_refresh_reject');
          if (actual) updateBackendControls(actual);
          else launch.disabled = false;
        }
      });
      close.addEventListener('click', async () => {
        close.disabled = true;
        try {
          const value = await api.closeBackend();
          status.textContent = value.message;
          close.hidden = !value.owned;
          launch.disabled = ['starting', 'ready', 'closing', 'stop_timeout'].includes(value.status);
        } catch (error) { status.textContent = error.message; }
        finally { close.disabled = false; }
      });
      api.onBackendChanged(updateBackendControls);
    }
  }, { once: true });
})();
