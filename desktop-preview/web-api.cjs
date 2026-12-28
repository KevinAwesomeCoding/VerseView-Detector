'use strict';

// Browser transport for the same guarded command writer used by Electron.
// No client-supplied paths, shell commands, IPC channels, or backend arguments.
const { exportSession } = require('./session-export.cjs');
const { importProfile } = require('./profile-transfer.cjs');
const operatorActions = new Set(['list_sessions', 'preview_session', 'resume_saved', 'save_session',
  'set_worship', 'set_ask_before_sending', 'emergency_save', 'set_context', 'verse_preview', 'chapter_browse', 'send_reference', 'display_suppressed',
  'preview_suggestion', 'dismiss_suggestion', 'clear_suggestions', 'clear_history', 'grid_preview',
  'connection_action', 'generate_notes', 'cancel_notes', 'prepare_export', 'prepare_memory_clear',
  'clear_memory', 'new_session', 'refresh_devices', 'test_microphone']);

function createWebApi({ observer, commands, manager, launchBackend, outlineOutput, version }) {
  const submit = (...args) => commands.submit(...args);
  const boolean = value => { if (typeof value !== 'boolean') throw new Error('Expected a boolean'); return value; };
  const download = (bytes, packet) => ({ status: 'download', message: 'Download prepared. Check your browser downloads.',
    download: { name: packet.name, base64: bytes.toString('base64') } });
  const api = {
    environment: async () => ({ platform: 'browser', hostPlatform: process.platform, version, packaged: false,
      capabilities: { nativeWindow: false, startup: false, globalShortcut: !!outlineOutput },
      appearance: { mode: 'solid', reason: 'Browser dashboard' } }),
    observer: () => observer.poll(),
    selectObserver: sessionId => observer.select(sessionId),
    transcriptPage: (sessionId, offset) => observer.transcriptPage(sessionId, offset),
    backendState: async () => manager.state,
    launchBackend: () => launchBackend(),
    closeBackend: () => manager.close(),
    startEngine: sessionId => submit(sessionId, 'start'),
    stopEngine: sessionId => submit(sessionId, 'stop'),
    clearOutput: sessionId => submit(sessionId, 'panic'),
    resolveCandidate: (sessionId, candidateId, approved) => submit(sessionId, boolean(approved) ? 'approve' : 'reject', candidateId),
    saveSettings: (sessionId, revision, changes) => submit(sessionId, 'save_settings', undefined, { revision, changes }),
    recoverSession: (sessionId, revision, restore) => submit(sessionId, boolean(restore) ? 'restore_session' : 'discard_session', undefined, undefined, revision),
    sendSuggestion: (sessionId, suggestionId) => submit(sessionId, 'send_suggestion', undefined, undefined, undefined, suggestionId),
    editOutline: (sessionId, revision, text) => submit(sessionId, 'edit_outline', undefined, undefined, undefined, undefined, { revision, text }),
    botControl: (sessionId, action) => {
      if (!['start_bot', 'stop_bot'].includes(action)) throw new Error('Invalid bot control');
      return submit(sessionId, action);
    },
    pullSettings: sessionId => submit(sessionId, 'pull_settings'),
    operator: (sessionId, action, value) => {
      if (!operatorActions.has(action)) throw new Error('Invalid operator request');
      return submit(sessionId, action, undefined, undefined, undefined, undefined, undefined, value);
    },
    exportSession: (sessionId, exportId) => exportSession({ reader: observer, manager, sessionId, exportId, deliver: download }),
    profileTransfer: async (sessionId, revision, kind, includeCredentials, text) => {
      boolean(includeCredentials);
      if (kind === 'export') {
        const packet = (await observer.poll()).session?.control?.connections?.export;
        if (packet?.include_credentials !== includeCredentials) throw new Error('Credential scope changed. Prepare the settings export again.');
        return exportSession({ reader: observer, manager, sessionId, exportId: revision, scope: 'connections', deliver: download });
      }
      if (typeof text !== 'string' || Buffer.byteLength(text) > 512 * 1024) throw new Error('Choose a JSON file under 512 KB');
      return importProfile({ reader: observer, manager, commands, sessionId, revision, kind, includeCredentials,
        readUpload: async () => Buffer.from(text) });
    },
    outlineOutputState: async () => outlineOutput ? outlineOutput.state() : { open: false, displays: [], browser: true },
    openOutlineOutput: (sessionId, target) => {
      if (!outlineOutput) throw new Error('Use the browser outline preview');
      return outlineOutput.open(sessionId, target);
    },
    closeOutlineOutput: async () => outlineOutput ? outlineOutput.close() : { open: false, displays: [], browser: true },
    panicShortcutStatus: async () => ({ state: 'browser', message: 'Shift+Escape clears presentation while this browser tab has focus. Global shortcuts belong to the desktop app.' })
  };
  return Object.freeze(api);
}

module.exports = { createWebApi };
