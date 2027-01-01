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
  const backendListeners = new Set();
  let blockCommands = () => {};
  const nativeInvoke = window.__TAURI_INTERNALS__?.invoke?.bind(window.__TAURI_INTERNALS__);
  const observerEnvelope = value => {
    if (!value || !/^[a-f0-9]{32}$/.test(value.session_id || '')
      || !Number.isSafeInteger(value.pid) || value.pid <= 0
      || value.host?.verification !== true
      || !/^[a-f0-9]{32}$/.test(value.control?.id || '')) return null;
    return {
      connection: 'connected',
      message: 'Isolated Python verification companion · fake devices/providers · no live services.',
      sources: [{ session_id: value.session_id, pid: value.pid, origin: value.origin,
        engine_state: value.engine_state || 'unknown', fresh: true }],
      selected: value.session_id,
      session: value
    };
  };
  const publish = () => { for (const callback of listeners) callback(currentSnapshot); };
  const unavailableSnapshot = message => ({ connection: 'unavailable', message, sources: [], selected: null, session: null });
  const refreshNative = async () => {
    if (!nativeInvoke) return;
    try {
      try {
        const raw = await nativeInvoke('observer_snapshot');
        const value = observerEnvelope(raw);
        if (value) {
          const signature = JSON.stringify(value);
          if (signature !== JSON.stringify(currentSnapshot)) {
            currentSnapshot = value;
            companionReady = true;
            publish();
          }
        } else if (currentSnapshot !== snapshot) {
          currentSnapshot = snapshot;
          publish();
        }
      } catch {
        const unavailable = unavailableSnapshot('Python companion observer feed is stale or unavailable.');
        if (JSON.stringify(unavailable) !== JSON.stringify(currentSnapshot)) {
          currentSnapshot = unavailable;
          publish();
        }
      }
      const backend = await nativeInvoke('backend_state');
      const signature = JSON.stringify(backend);
      if (signature !== previousBackend) {
        previousBackend = signature;
        companionReady = backend?.status === 'ready';
        if (!companionReady && currentSnapshot !== snapshot) {
          currentSnapshot = snapshot;
          publish();
        }
        for (const callback of backendListeners) callback(backend);
        blockCommands();
      }
    } catch { /* Keep the last known backend phase when the host IPC itself is unavailable. */ }
  };
  const unavailable = name => Promise.reject(new Error(`${name} is unavailable in this ${nativeInvoke ? 'isolated QA session' : 'read-only Tauri fixture'}.`));
  const subscribe = callback => { listeners.add(callback); return () => listeners.delete(callback); };
  const uiAction = button => {
    if (button.dataset.engineAction) return button.dataset.engineAction;
    if (button.hasAttribute('data-consumer-prepare')) return 'start';
    if (button.hasAttribute('data-new-session')) return 'new_session';
    if (button.hasAttribute('data-live-stop')) return 'stop';
    if (button.hasAttribute('data-save-settings')) return 'save_settings';
    if (button.hasAttribute('data-outline-save')) return 'edit_outline';
    const operator = {
      open: 'list_sessions', recovery: 'list_sessions', list: 'list_sessions', preview: 'preview_session',
      'text-page': 'preview_session', resume: 'resume_saved', 'resume-listen': 'resume_saved',
      worship: 'set_worship', save: 'save_session', emergency: 'emergency_save', 'new-listen': 'new_session'
    }[button.dataset.operator];
    if (operator) return operator;
    const notes = { generate: 'generate_notes', cancel: 'cancel_notes' }[button.dataset.notes];
    if (notes) return notes;
    return '';
  };
  const api = {
    isFixture: true,
    environment: async () => ({ platform: 'win32', version: '0.1.0', packaged: false, buildId: 'phase9-fixture', appearance: { mode: 'solid', theme: 'glass', reason: 'Native materials are not wired in this phase.' } }),
    observer: async () => {
      if (nativeInvoke) {
        try {
          const value = observerEnvelope(await nativeInvoke('observer_snapshot'));
          if (value) { currentSnapshot = value; companionReady = true; return value; }
        } catch { /* Keep the visibly synthetic snapshot until QA readiness. */ }
      }
      return currentSnapshot;
    },
    selectObserver: async () => currentSnapshot,
    backendState: async () => nativeInvoke ? nativeInvoke('backend_state') : ({ status: 'unavailable', owned: false, message: 'Python companion is disabled.' }),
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
    transcriptPage: async (_id, _offset) => ({ rows: transcript, more: false }),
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
    const value = await nativeInvoke('observer_snapshot');
    if (!value?.control?.id) return unavailable(action);
    return nativeInvoke('submit_engine_action', { sessionId: id, controlId: value.control.id, action, payload });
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
      launch.addEventListener('click', async () => {
        launch.disabled = true;
        status.textContent = 'Starting verification backend…';
        try {
          const value = await api.launchBackend();
          status.textContent = value.message;
          close.hidden = value.status !== 'ready';
          await refreshNative();
        } catch (error) { status.textContent = error.message; }
        finally { launch.disabled = false; }
      });
      close.addEventListener('click', async () => {
        close.disabled = true;
        try {
          const value = await api.closeBackend();
          status.textContent = value.message;
          close.hidden = true;
        } catch (error) { status.textContent = error.message; }
        finally { close.disabled = false; }
      });
      api.onBackendChanged(value => { status.textContent = value.message; close.hidden = value.status !== 'ready'; });
    }
    blockCommands = () => {
      const selectors = [
        '[data-consumer-prepare]', '[data-live-stop]', '[data-engine-action]', '[data-new-session]',
        '[data-save-settings]', '[data-refresh-mics]', '[data-test-mic]', '[data-add-stream]',
        '[data-outline-save]', '[data-outline-open]', '[data-outline-close]', '[data-notes]',
        '[data-open-releases]', '[data-operator="open"]', '[data-operator="recovery"]',
        '[data-operator="list"]', '[data-operator="preview"]', '[data-operator="text-page"]',
        '[data-operator="resume"]', '[data-operator="resume-listen"]', '[data-operator="new-listen"]',
        '[data-operator="worship"]', '[data-operator="save"]', '[data-operator="emergency"]', '[data-operator="pin"]'
      ];
      for (const button of document.querySelectorAll(selectors.join(','))) {
        const action = uiAction(button);
        const available = companionReady && Boolean(action)
          && currentSnapshot?.session?.control?.actions?.includes(action);
        button.disabled = !available;
        button.setAttribute('aria-disabled', String(!available));
        if (!available) button.title = 'This action is not currently offered by the isolated Python QA companion.';
      }
    };
    blockCommands();
    new MutationObserver(blockCommands).observe(document.getElementById('preview-surface'), { childList: true, subtree: true });
  }, { once: true });
})();
