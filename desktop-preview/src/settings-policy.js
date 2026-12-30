/* Shared typed settings boundary for the renderer and Electron main process. */
(function (root) {
  'use strict';
  const cloud = typeof module !== 'undefined' && module.exports ? require('./cloud-policy.js') : root.cloudPolicy;
  const session = typeof module !== 'undefined' && module.exports ? require('./session-policy.js') : root.sessionPolicy;
  const options = typeof module !== 'undefined' && module.exports ? require('./options-policy.js') : root.optionsPolicy;
  const languages = { English: 'en', Malayalam: 'ml', Hindi: 'hi', 'Multi-Language': 'multi' };
  const providers = { deepgram: 'Deepgram', sarvam: 'Sarvam AI', assemblyai_pro: 'AssemblyAI (Universal-3 Pro)',
    assemblyai_multilingual: 'AssemblyAI (Universal-3 Multilingual)', gladia: 'Gladia', gcp: 'Google Cloud STT', local_whisper: 'Local Whisper', azure: 'Azure Speech', ai4bharat: 'AI4Bharat IndicConformer (local)' };
  // Operator-reported combinations only; this is provenance, not a benchmark or a credential check.
  const operatorReported = new Set(['en:deepgram', 'ml:gcp', 'ml:sarvam']);
  const bibles = ['KJV', 'WEB', 'ASV', 'NET', 'NLT', 'NIV', 'ESV', 'NASB', 'NKJV', 'AMP', 'CSB', 'MSG', 'OEB', 'WEBBE'];
  const detectionDefaults = {confidence: .75, manual_confirm: true, verify: true, verse_interrupt: false, spoken_numeral_mode: false, smart_amen: true, auto_clear_verse: true, auto_clear_verse_seconds: 60, auto_save_notes: true};
  const watcherDefaults = {watcher_enabled:false,watcher_provider:'groq',watcher_batch_interval:5,watcher_auto_confidence:.85,watcher_passive_confidence:.60,watcher_window_lines:10,watcher_window_seconds:40,watcher_cooldown:60};
  const watcherProviders={groq:'Groq',cerebras:'Cerebras',mistral:'Mistral',local:'Local LLM',freepi:'FreePI (separate opt-in)'};
  const freepiRoleAcks=[['watcher_provider','freepi_watcher_data_ack'],['outline_provider','freepi_outline_data_ack'],['summary_provider','freepi_summary_data_ack']];
  const freepiActive=values=>['onwards_provider','watcher_provider','outline_provider','summary_provider'].some(key=>values?.[key]==='freepi');
  const freepiAckComplete=values=>freepiRoleAcks.every(([route,ack])=>values?.[route]!=='freepi'||values?.[ack]===true);
  const defaults={stt_model:'auto',secondary_stt_model:'auto',...detectionDefaults,...watcherDefaults,...session.defaults,...options.defaults};
  const fields = ['language', 'stt_engine', 'stt_model', 'dual_stt_enabled', 'secondary_language', 'secondary_stt_engine', 'secondary_stt_model', 'mic_index', 'mic_device_key', 'remote_url', 'bible_translation', ...Object.keys(defaults)];
  function providersFor(language) {
    const allowed = ['deepgram', 'gladia', 'gcp', 'local_whisper'];
    if (language === 'multi') allowed.splice(allowed.indexOf('gladia'), 1);
    if (['en','ml'].includes(language)) allowed.push('azure');
    if (language === 'ml') allowed.push('ai4bharat');
    if (['ml', 'hi'].includes(language)) allowed.splice(1, 0, 'sarvam');
    if (language === 'ml') allowed.splice(0, 1);
    if (language === 'en') allowed.splice(1, 0, 'assemblyai_pro', 'assemblyai_multilingual');
    if (language === 'multi') allowed.splice(1, 0, 'assemblyai_multilingual');
    return allowed;
  }
  function providerIsReported(language, provider) { return operatorReported.has(`${language}:${provider}`); }
  function validField(key, value) {
    if(Object.hasOwn(options.defaults,key))return options.valid(key,value);
    if(Object.hasOwn(session.defaults,key))return session.valid(key,value);
    if(key==='watcher_enabled')return typeof value==='boolean';
    if(key==='watcher_provider')return typeof value==='string'&&Object.hasOwn(watcherProviders,value);
    if(Object.hasOwn(watcherDefaults,key)){
      const bounds={watcher_batch_interval:[1,300],watcher_auto_confidence:[0,1],watcher_passive_confidence:[0,1],watcher_window_lines:[1,100],watcher_window_seconds:[5,600],watcher_cooldown:[0,3600]};
      const [low,high]=bounds[key];
      return typeof value==='number'&&Number.isFinite(value)&&value>=low&&value<=high&&(!['watcher_window_lines','watcher_window_seconds','watcher_cooldown'].includes(key)||Number.isInteger(value));
    }
    if (key === 'confidence') return typeof value === 'number' && Number.isFinite(value) && value >= .5 && value <= 1;
    if (key === 'auto_clear_verse_seconds') return Number.isInteger(value) && value >= 5 && value <= 3600;
    if (Object.hasOwn(detectionDefaults, key)) return typeof value === 'boolean';
    if (key === 'language') return typeof value === 'string' && Object.hasOwn(languages, value);
    if (['stt_engine', 'secondary_stt_engine'].includes(key)) return typeof value === 'string' && Object.hasOwn(providers, value);
    if (['stt_model','secondary_stt_model'].includes(key)) return ['auto','nova-3','nova-2'].includes(value);
    if (key === 'dual_stt_enabled') return typeof value === 'boolean';
    if (key === 'secondary_language') return value === null || ['en', 'ml', 'hi'].includes(value);
    if (key === 'mic_index') return Number.isSafeInteger(value) && value >= 0;
    if (key === 'mic_device_key') return typeof value === 'string' && (value === 'system-default' || !value || /^[a-f0-9]{32}$/.test(value));
    if (key === 'remote_url') {
      if (typeof value !== 'string' || value.length > 512 || /[\s\x00-\x1f\x7f]/.test(value)) return false;
      try { const url = new URL(value); return ['http:', 'https:'].includes(url.protocol) && !!url.hostname
        && !url.username && !url.password && !url.search && !url.hash && (!url.port || Number(url.port) > 0); } catch { return false; }
    }
    return key === 'bible_translation' && bibles.includes(value);
  }
  function validatePatch(value) {
    if(value&&Object.keys(value).length===1&&Object.hasOwn(value,'connection_secrets'))return {connection_secrets:options.validateSecrets(value.connection_secrets)};
    if (value && Object.keys(value).length === 1 && Object.hasOwn(value, 'cloud_settings')) return {cloud_settings: cloud.validate(value.cloud_settings)};
    if (!value || typeof value !== 'object' || Array.isArray(value) || !Object.keys(value).length
      || Object.keys(value).some(key => !fields.includes(key) || !validField(key, value[key]))) throw new Error('Invalid settings changes');
    return Object.fromEntries(Object.entries(value));
  }
  function decode(value) {
    if (!value || !/^[a-f0-9]{32}$/.test(value.revision) || !value.values || !Array.isArray(value.devices)) return null;
    const projectValues = raw => {
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
      const values = {};
      for (const key of fields) {
      const item = raw[key] ?? defaults[key];
      // Invalid legacy values stay empty so the user can correct them without exporting arbitrary text.
      values[key] = validField(key, item) ? item : Object.hasOwn(defaults, key) ? defaults[key] : key === 'mic_index' ? -1 : key === 'secondary_language' ? null : key === 'dual_stt_enabled' ? false : '';
      }
      return values;
    };
    const values = projectValues(value.values);
    const deviceStatus = value.devices_status && ['checking', 'ready', 'empty', 'failed'].includes(value.devices_status.status)
      ? { status: value.devices_status.status, message: typeof value.devices_status.message === 'string' ? value.devices_status.message.slice(0, 180) : '',
          test: value.devices_status.test && ['idle', 'checking', 'signal', 'quiet', 'failed', 'cancelled'].includes(value.devices_status.test.status)
            ? { status: value.devices_status.test.status, message: typeof value.devices_status.test.message === 'string' ? value.devices_status.test.message.slice(0, 180) : '' }
            : { status: 'idle', message: '' } }
      : { status: 'unknown', message: '' };
    const applyEffects = value.apply_effects && typeof value.apply_effects === 'object' ? {
      immediate: Array.isArray(value.apply_effects.immediate) ? value.apply_effects.immediate.filter(key => fields.includes(key)).slice(0, fields.length) : [],
      next_start: Array.isArray(value.apply_effects.next_start) ? value.apply_effects.next_start.filter(key => fields.includes(key)).slice(0, fields.length) : [],
      pending: value.apply_effects.pending === true,
      status: ['reconnecting', 'applied', 'recovered', 'recovery_required'].includes(value.apply_effects.status) ? value.apply_effects.status : '',
      streams: Array.isArray(value.apply_effects.streams) ? value.apply_effects.streams.filter(role => role === 'primary' || role === 'secondary').slice(0, 2) : [],
      message: typeof value.apply_effects.message === 'string' ? value.apply_effects.message.slice(0, 180) : ''
    } : { immediate: [], next_start: [] };
    const audioStatus = {};
    if (value.audio_status && typeof value.audio_status === 'object') for (const role of ['primary', 'secondary']) {
      const row = value.audio_status[role];
      if (row && typeof row === 'object') audioStatus[role] = {
        level_dbfs: typeof row.level_dbfs === 'number' && Number.isFinite(row.level_dbfs) ? Math.max(-90, Math.min(0, row.level_dbfs)) : null,
        has_frames: row.has_frames === true,
        age_seconds: typeof row.age_seconds === 'number' && Number.isFinite(row.age_seconds) ? Math.max(0, Math.min(60, row.age_seconds)) : 60
      };
    }
    return { revision: value.revision, devices_revision: /^[a-f0-9]{32}$/.test(value.devices_revision || '') ? value.devices_revision : '',
      values, active_values: projectValues(value.active_values), apply_effects: applyEffects,
      cloud: cloud.decode(value.cloud), devices_status: deviceStatus, audio_status: audioStatus, devices: value.devices.slice(0, 256)
      .filter(item => item && Number.isSafeInteger(item.id) && item.id >= 0 && typeof item.label === 'string')
      .map(item => ({ id: item.id, stable_id: typeof item.stable_id === 'string' && /^[a-f0-9]{32}$/.test(item.stable_id) ? item.stable_id : '', label: item.label.slice(0, 160), is_default: item.is_default === true })) };
  }
  const api = Object.freeze({ languages, providers, bibles, fields, watcherProviders, freepiRoleAcks, freepiActive, freepiAckComplete, providersFor, providerIsReported, validatePatch, decode });
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.settingsPolicy = api;
})(globalThis);
