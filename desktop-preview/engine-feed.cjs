'use strict';
const fs = require('node:fs');
const path = require('node:path');
const settingsPolicy = require('./src/settings-policy.js');
const optionsPolicy = require('./src/options-policy.js');

const MAX_BYTES = 2 * 1024 * 1024;
const FRESH_MS = 6000;
const text = (value, limit = 2000) => typeof value === 'string' ? value.slice(0, limit) : '';
const timestamp = value => typeof value === 'string' && Number.isFinite(Date.parse(value)) ? value : null;
const role = value => ['primary', 'secondary'].includes(value) ? value : 'unknown';

function feedDirectory({ platform, appData, home }) {
  const paths = platform === 'win32' ? path.win32 : path.posix;
  return platform === 'linux' ? paths.join(home, '.verseview', 'Observer') : paths.join(appData, 'VerseView', 'Observer');
}

function decodeControl(value) {
  if (!value || !/^[a-f0-9]{32}$/.test(value.id) || !['stopped', 'starting', 'running', 'stopping', 'closed'].includes(value.state)) return null;
  return { id: value.id, state: value.state, ask_before_sending:value.ask_before_sending===true,
    actions: Array.isArray(value.actions) ? value.actions.filter(action => ['display_suppressed', 'set_ask_before_sending', 'start', 'stop', 'save_settings', 'refresh_devices', 'test_microphone', 'retry_stream', 'panic', 'restore_session', 'discard_session', 'send_suggestion', 'edit_outline', 'start_bot', 'stop_bot', 'pull_settings', 'list_sessions', 'preview_session', 'resume_saved', 'save_session', 'set_worship', 'emergency_save', 'set_context', 'verse_preview', 'chapter_browse', 'send_reference', 'preview_suggestion', 'dismiss_suggestion', 'clear_suggestions', 'clear_history', 'grid_preview', 'connection_action', 'generate_notes', 'cancel_notes', 'prepare_export', 'prepare_memory_clear', 'clear_memory', 'new_session'].includes(action)) : [],
    recovery: decodeRecovery(value.recovery),
    operator: decodeOperator(value.operator),
    verses: decodeVerses(value.verses),
    suggestions: decodeSuggestions(value.suggestions),
    notes:decodeNotes(value.notes),
    connections:decodeConnections(value.connections),
    session_setup:decodeSetup(value.session_setup),
    outline:decodeOutline(value.outline),
    bot:decodeBot(value.bot),
    sync:decodeSync(value.sync),
    settings: settingsPolicy.decode(value.settings),
    pending: (Array.isArray(value.pending) ? value.pending : []).slice(0, 16)
      .filter(item => item && text(item.candidate_id, 128) && text(item.reference, 128))
      .map(item => ({ candidate_id: text(item.candidate_id, 128), reference: text(item.reference, 128),
        confidence: Number.isFinite(item.confidence) ? Math.max(0, Math.min(1, item.confidence)) : 0,
        source: text(item.source, 64), stream: role(item.stream), context:{before:text(item.context?.before,200),detected:text(item.context?.detected,300),after:text(item.context?.after,200)} })),
    results: (Array.isArray(value.results) ? value.results : []).slice(-32)
      .filter(item => item && /^[a-f0-9]{32}$/.test(item.id))
      .map(item => ({ id: item.id, action: text(item.action, 32), outcome: text(item.outcome, 24), reason: text(item.reason, 200) })) };
}

function decodeConnections(v){
 const id=x=>/^[a-f0-9]{32}$/.test(x||'')?x:null;
 if(!v||!['idle','running','complete','failed','cancelled'].includes(v.status))return null;
 const p=v.export,r=v.atem_review;
 return {local_targets:Object.fromEntries(['verse','outline','summary','watcher'].map(r=>[r,{endpoint:text(v.local_targets?.[r]?.endpoint,512),model:text(v.local_targets?.[r]?.model,160),keep_alive:text(v.local_targets?.[r]?.keep_alive,20)}])),status:v.status,message:text(v.message,500),operation:text(v.operation,40),endpoint:text(v.endpoint,512),model:text(v.model,160),role:text(v.role,20),completed_at:timestamp(v.completed_at),busy:v.busy===true,gcp_configured:v.gcp_configured===true,discovered:text(v.discovered,48),credentials:Object.fromEntries(optionsPolicy.secrets.map(k=>[k,v.credentials?.[k]===true])),
 export:p&&id(p.id)&&id(p.source_id)&&/^[a-f0-9]{64}$/.test(p.sha256||'')?{id:p.id,source_id:p.source_id,sha256:p.sha256,kind:'profile',name:'VerseView-settings.json',include_credentials:p.include_credentials===true}:null,
 atem_review:r&&id(r.id)&&id(r.settings_revision)?{id:r.id,target:text(r.target,48),settings_revision:r.settings_revision,message:text(r.message,500)}:null};
}

function decodeSetup(v){
 if(!v||!['ready','invalid'].includes(v.status))return null;
 return {status:v.status,message:text(v.message,400),problem:text(v.problem,240),timezone:text(v.timezone,80),clock:text(v.clock,64),selected:text(v.selected,20),language:text(v.language,20),provider:text(v.provider,40),dual:v.dual===true,secondary_language:text(v.secondary_language,10),secondary_provider:text(v.secondary_provider,40)};
}

function decodeNotes(v){
  const id=x=>/^[a-f0-9]{32}$/.test(x||'')?x:null;
  if(!v||!id(v.revision))return null;
  const e=v.export,a=v.auto||{},r=v.memory_review;
  return {revision:v.revision,status:['idle','generating','ready','failed','cancelled','interrupted'].includes(v.status)?v.status:'failed',
    message:text(v.message,500),busy:v.busy===true,pending_auto:v.pending_auto===true,route:text(v.route,240),request:v.request&&id(v.request.source_id)?{source_id:v.request.source_id,captured_at:timestamp(v.request.captured_at)}:null,text:text(v.text,200000),
    source_id:id(v.source_id),captured_at:timestamp(v.captured_at),generated_at:timestamp(v.generated_at),result_route:text(v.result_route,240),
    auto:{status:text(a.status,32),saved_at:timestamp(a.saved_at),transcript_path:text(a.transcript_path,1024),notes_path:text(a.notes_path,1024),message:text(a.message,500)},
    export:e&&id(e.id)&&id(e.source_id)&&/^[a-f0-9]{64}$/.test(e.sha256||'')&&['notes','transcript','references','all'].includes(e.kind)?{id:e.id,kind:e.kind,sha256:e.sha256,source_id:e.source_id,name:text(e.name,100)}:null,
    memory_review:r&&id(r.revision)?{revision:r.revision,source_id:id(r.source_id),scope:text(r.scope,700)}:null};
}

function decodeVerses(v){
  const id=x=>/^[a-f0-9]{32}$/.test(x||'')?x:null;
  if(!v||!id(v.context?.revision))return null;
  const status=x=>['loading','ready','unavailable','stale'].includes(x)?x:'unavailable';
  const selected=v.selected,chapter=v.chapter,sent=v.last_send;
  return {context:{revision:v.context.revision,book:text(v.context.book,64),chapter:text(v.context.chapter,3),verse:text(v.context.verse,3),staged:v.context.staged===true},
    history_revision:id(v.history_revision),grid:v.grid&&id(v.grid.revision)?{reference:text(v.grid.reference,128),revision:v.grid.revision,count:Number.isInteger(v.grid.count)&&v.grid.count>0&&v.grid.count<=176?v.grid.count:null,current:text(v.grid.current,3),numbering:'KJV',note:text(v.grid.note,240)}:null,
    translation:text(v.translation,64),message:text(v.message,400),lookup_busy:v.lookup_busy===true,send_busy:v.send_busy===true,
    books:(Array.isArray(v.books)?v.books:[]).slice(0,66).filter(b=>b&&text(b.name,64)&&Number.isInteger(b.chapters)&&b.chapters>0&&b.chapters<=150).map(b=>({name:text(b.name,64),chapters:b.chapters})),
    history:(Array.isArray(v.history)?v.history:[]).slice(-128).filter(r=>r&&text(r.reference,128)).map(r=>({reference:text(r.reference,128),time:text(r.time,32)})),
    selected:selected&&id(selected.id)?{id:selected.id,reference:text(selected.reference,128),translation:text(selected.translation,64),text:text(selected.text,6000),status:status(selected.status)}:null,
    chapter:chapter?{reference:text(chapter.reference,128),translation:text(chapter.translation,64),page:Number.isInteger(chapter.page)?Math.max(0,Math.min(24,chapter.page)):0,more:chapter.more===true,status:status(chapter.status),
      rows:(Array.isArray(chapter.rows)?chapter.rows:[]).slice(0,8).filter(r=>r&&text(r.reference,128)).map(r=>({reference:text(r.reference,128),text:text(r.text,6000)}))}:null,
    last_send:sent&&id(sent.candidate_id)?{candidate_id:sent.candidate_id,reference:text(sent.reference,128),outcome:text(sent.outcome,64),reason:text(sent.reason,400)}:null};
}

function decodeOperator(v){
  if(!v||typeof v.worship!=='boolean')return null;
  const id=s=>/^[a-f0-9]{32}$/.test(s||'')?s:null;
  const kind=s=>['session','transcript','invalid'].includes(s)?s:'invalid';
  const l=v.library||{},p=l.selected;
  return {worship:v.worship,emergency:v.emergency===true,busy:v.busy===true,status:text(v.status,20),message:text(v.message,500),
    saved:v.saved&&id(v.saved.id)?{id:v.saved.id,saved_at:timestamp(v.saved.saved_at)}:null,
    library:{page:Number.isInteger(l.page)?Math.max(0,Math.min(499,l.page)):0,more:l.more===true,message:text(l.message,400),
      rows:(Array.isArray(l.rows)?l.rows:[]).slice(0,20).filter(r=>r&&id(r.id)).map(r=>({id:r.id,revision:id(r.revision),kind:kind(r.kind),saved_at:timestamp(r.saved_at),reason:text(r.reason,40),resumable:r.resumable===true&&r.kind==='session'})),
      selected:p&&id(p.id)&&id(p.revision)?{id:p.id,revision:p.revision,kind:kind(p.kind),saved_at:timestamp(p.saved_at),offset:Number.isInteger(p.offset)?p.offset:0,more:p.more===true,
        primary:text(p.primary,4000),secondary:text(p.secondary,4000),outline:text(p.outline,4000),languages:{primary:text(p.languages?.primary,10),secondary:text(p.languages?.secondary,10)},
        sources:{primary:p.sources?.primary==='speech'?'speech':'context',secondary:p.sources?.secondary==='speech'?'speech':'context'},
        references:(Array.isArray(p.references)?p.references:[]).slice(-20).map(x=>text(x,128)),resumable:p.resumable===true&&p.kind==='session'}:null}};
}

function decodeSync(value){
  if(!value||!['idle','pulling','applied','unchanged','failed','conflict'].includes(value.status))return null;
  return {status:value.status,message:text(value.message,400),configured:value.configured===true,busy:value.busy===true,
    updated_count:Number.isInteger(value.updated_count)?Math.min(13,Math.max(0,value.updated_count)):0,completed_at:timestamp(value.completed_at)};
}

function decodeBot(value){
  if(!value||!['stopped','starting','online','reconnecting','degraded','stopping','failed'].includes(value.status))return null;
  return {status:value.status,message:text(value.message,400),phase:text(value.phase,40),
    engine_status:text(value.engine_status,32),presentation_status:text(value.presentation_status,32),configured:value.configured===true,
    verification:value.verification===true,pid:Number.isSafeInteger(value.pid)&&value.pid>0?value.pid:null,
    proof:value.proof?{frozen:value.proof.frozen===true,guiImported:value.proof.guiImported===true}:null,
    events:(Array.isArray(value.events)?value.events:[]).slice(-32)
      .filter(row=>row&&/^[a-f0-9]{32}$/.test(row.id||'')&&['/start','/stop','/status','/version','/goto','/next','/prev','/present','/clear','/close'].includes(row.route)&&timestamp(row.timestamp))
      .map(row=>({id:row.id,route:row.route,timestamp:row.timestamp,http_status:Number.isInteger(row.http_status)?row.http_status:0,
        outcome:row.outcome==='acknowledged'?'acknowledged':row.outcome==='unknown'?'unknown':'rejected'}))};
}

function decodeOutline(value){
  if(!value||!/^[a-f0-9]{32}$/.test(value.revision||'')||typeof value.text!=='string'||value.text.length>4000)return null;
  return {revision:value.revision,text:value.text,source:['manual','model'].includes(value.source)?value.source:'',
    updated_at:timestamp(value.updated_at),enabled:value.enabled===true,active:value.active===true,
    provider_ready:value.provider_ready===true,status:['idle','waiting','generating','error','edited','updated','stopped'].includes(value.status)?value.status:'idle',
    message:text(value.message,400)};
}

function decodeSuggestions(value) {
  if (!value || typeof value.enabled !== 'boolean') return null;
  const count = key => Number.isSafeInteger(value[key]) ? Math.max(0, Math.min(1000000, value[key])) : 0;
  return {revision:/^[a-f0-9]{32}$/.test(value.revision||'')?value.revision:null,phase:['off','stopped','waiting','scanning','suggested','configuration_required','rate_limited','budget_limited','failed'].includes(value.phase)?value.phase:'waiting',effective_route:['free-profile','groq','cerebras','mistral','local'].includes(value.effective_route)?value.effective_route:'',enabled:value.enabled,active:value.active === true,has_clients:value.has_clients === true,busy:value.busy === true,
    cycles:count('cycles'),suggested:count('suggested'),discarded:count('discarded'),
    rows:(Array.isArray(value.rows) ? value.rows : []).slice(-6)
      .filter(row => row && /^[a-f0-9]{32}$/.test(row.id || '') && text(row.reference,128) && timestamp(row.created_at)
        && ['auto_suggest','passive_suggest'].includes(row.kind) && ['available','sending','accepted','review','unknown'].includes(row.state))
      .map(row => ({id:row.id,reference:text(row.reference,128),created_at:row.created_at,kind:row.kind,state:row.state,
        confidence:Number.isFinite(row.confidence) ? Math.min(1,Math.max(0,row.confidence)) : 0,
        candidate_id:/^[a-f0-9]{32}$/.test(row.candidate_id || '') ? row.candidate_id : null,
        stream:role(row.stream),language:['en','ml','hi','multi'].includes(row.language) ? row.language : 'und',
        reasoning:text(row.reasoning,400),outcome:text(row.outcome,64),message:text(row.message,400)}))};
}

function decodeRecovery(value) {
  if (!value || !['none', 'available', 'staged', 'invalid', 'saved'].includes(value.status)) return null;
  const preview = value.preview;
  const language = role => ['en', 'ml', 'hi', 'multi'].includes(preview?.languages?.[role]) ? preview.languages[role] : 'und';
  return { status: value.status, revision: /^[a-f0-9]{32}$/.test(value.revision || '') ? value.revision : null,
    message: text(value.message, 400), saved_at: timestamp(value.saved_at), reason: text(value.reason, 32),
    verse_count: Number.isSafeInteger(value.verse_count) ? Math.max(0, Math.min(4096, value.verse_count)) : 0,
    preview: preview && ['available', 'staged'].includes(value.status) ? {
      primary: text(preview.primary, 2000), secondary: text(preview.secondary, 2000),
      languages: { primary: language('primary'), secondary: language('secondary') },
      sources: { primary: preview.sources?.primary === 'speech' ? 'speech' : 'context',
        secondary: preview.sources?.secondary === 'speech' ? 'speech' : 'context' },
      references: Array.isArray(preview.references) ? preview.references.slice(-10).map(ref => text(ref, 128)) : [] } : null };
}

function decodeSnapshot(value, now = Date.now()) {
  if (!value || value.schema !== 1 || !/^[a-f0-9]{32}$/.test(value.session_id)
    || !Number.isSafeInteger(value.pid) || value.pid <= 0 || !Number.isSafeInteger(value.revision) || value.revision < 0
    || !['engine', 'callback-replay'].includes(value.origin) || !timestamp(value.updated_at)
    || Date.parse(value.updated_at) > now + 10000 || !timestamp(value.started_at)
    || !Array.isArray(value.transcripts) || !Array.isArray(value.delivery_events) || !value.config?.streams) {
    throw new Error('Unsupported observer snapshot');
  }
  const config = { bible_translation: text(value.config.bible_translation, 64), streams: {} };
  const streams = {};
  for (const stream of ['primary', 'secondary']) {
    const item = value.config.streams[stream];
    if (!item || typeof item.enabled !== 'boolean') throw new Error('Invalid stream configuration');
    config.streams[stream] = { language: text(item.language, 24), provider: text(item.provider, 64),
      model: ['nova-3','nova-2'].includes(item.model)?item.model:'', enabled: item.enabled };
    streams[stream] = { state: text(value.streams?.[stream]?.state, 64),
      last_transcript_at: timestamp(value.streams?.[stream]?.last_transcript_at) };
  }
  const transcripts = value.transcripts.slice(-48).filter(item => item && timestamp(item.timestamp) && text(item.text))
    .map(item => ({ id: text(item.id, 128), stream: role(item.stream), timestamp: item.timestamp,
      language: text(item.language, 24), provider: text(item.provider, 64), text: text(item.text), text_kind:item.text_kind==='transliteration'?'transliteration':'transcription',
      translation: text(item.translation), is_final: item.is_final === true }));
  const delivery_events = value.delivery_events.slice(-192).filter(item => item && text(item.candidate_id) && timestamp(item.timestamp))
    .map(item => ({ candidate_id: text(item.candidate_id, 128), reference: text(item.reference, 128),
      stream: role(item.stream), language: text(item.language, 24), source: text(item.source, 64),
      timestamp: item.timestamp, stage: text(item.stage, 64), outcome: text(item.outcome, 64), reason: text(item.reason, 400),
      transcript_id: text(item.transcript_id, 64), trigger_text: text(item.trigger_text, 2000),
      trigger_translation: text(item.trigger_translation, 2000) }));
  return { schema: 1, session_id: value.session_id, pid: value.pid, origin: value.origin,
    started_at: value.started_at, updated_at: value.updated_at, revision: value.revision,
    host: value.host?.managed === true ? { managed: true, verification: value.host.verification === true,
      notice: text(value.host.notice, 500), warmup: decodeWarmup(value.host.warmup) } : null,
    remote_connection: decodeRemoteConnection(value.remote_connection),
    connection_events: (Array.isArray(value.connection_events) ? value.connection_events : []).slice(-16).map(decodeRemoteConnection).filter(Boolean),
    engine_state: text(value.engine_state, 64), history_available: value.history_available === true,
    config, streams, transcripts, delivery_events, control: decodeControl(value.control) };
}

function decodeRemoteConnection(value) {
  if (!value || !['connecting','retrying','connected','failed','cancelled'].includes(value.status)
    || !Number.isInteger(value.attempt) || value.attempt < 1 || value.attempt > 5 || !timestamp(value.timestamp)) return null;
  return {status: value.status, attempt: value.attempt, maximum: 5, timestamp: value.timestamp,
    reason: ['browser','remote','controls'].includes(value.reason) ? value.reason : '',
    retry_seconds: value.status === 'retrying' ? 5 : 0};
}

function decodeWarmup(value) {
  if (!value || !['off', 'skipped', 'running', 'complete', 'failed', 'cancelled', 'busy'].includes(value.status)) return null;
  return { status: value.status, total: Number.isSafeInteger(value.total) ? Math.min(4, Math.max(0, value.total)) : 0,
    roles: (Array.isArray(value.roles) ? value.roles : []).slice(0, 4)
      .filter(row => row && ['verse', 'outline', 'summary', 'watcher'].includes(row.role) && ['warmed', 'failed'].includes(row.status))
      .map(row => ({ role: row.role, status: row.status,
        elapsed_seconds: Number.isFinite(row.elapsed_seconds) ? Math.min(86400, Math.max(0, row.elapsed_seconds)) : 0 })) };
}

const DEFAULT_POLL_INTERVAL_MS = 250;

class EngineFeedReader {
  constructor({ directory, onChange = () => {}, clock = Date.now, interval = DEFAULT_POLL_INTERVAL_MS }) {
    this.directory = directory;
    this.onChange = onChange;
    this.clock = clock;
    this.interval = interval;
    this.selected = null;
    this.selectedOwner = null;
    this.snapshot = { connection: 'waiting', message: 'Waiting for an observer-enabled detector', sources: [], session: null };
    this.signature = '';
    this.cache = new Map();
  }

  select(sessionId) {
    if (sessionId !== null && (!/^[a-f0-9]{32}$/.test(sessionId) || !this.snapshot.sources.some(source => source.session_id === sessionId))) {
      throw new Error('Unknown observer session');
    }
    this.selected = sessionId;
    return this.poll();
  }

  async transcriptPage(sessionId, offset = 0) {
    if (!/^[a-f0-9]{32}$/.test(sessionId || '') || !Number.isSafeInteger(offset) || offset < 0
      || this.snapshot.session?.session_id !== sessionId) throw new Error('Transcript session unavailable');
    if (!this.snapshot.session.history_available) return { available: false, rows: [], next: offset, complete: true };
    let handle;
    try {
      handle = await fs.promises.open(path.join(this.directory, `transcript-${sessionId}.jsonl`), fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0));
      const stat = await handle.stat();
      if (!stat.isFile() || offset > stat.size) throw new Error('Invalid history');
      const buffer = Buffer.alloc(512 * 1024);
      const { bytesRead } = await handle.read(buffer, 0, buffer.length, offset);
      const end = buffer.subarray(0, bytesRead).lastIndexOf(10) + 1;
      if (bytesRead === buffer.length && !end) throw new Error('Oversized history record');
      const rows = buffer.subarray(0, end).toString('utf8').split('\n').filter(Boolean).map(line => {
        const row = JSON.parse(line);
        if (!/^[a-f0-9]{32}$/.test(row.id || '')) throw new Error('Invalid transcript identity');
        if (row.update === true) return { id: row.id, update: true, translation: text(row.translation) };
        if (!['primary','secondary'].includes(row.stream) || !timestamp(row.timestamp) || row.is_final !== true
          || typeof row.text !== 'string' || row.text.length > 32768) throw new Error('Invalid transcript');
        return { id: row.id, stream: row.stream, timestamp: row.timestamp, language: text(row.language,24),
          text: row.text, text_kind:row.text_kind==='transliteration'?'transliteration':'transcription', translation: text(row.translation), is_final: true };
      });
      return { available: true, rows, next: offset + end, complete: offset + bytesRead >= stat.size,
        pending: end < bytesRead };
    } catch (error) {
      if (error.code === 'ENOENT' && offset === 0) return { available: true, rows: [], next: 0, complete: true };
      throw new Error('Session history could not be read. Recent speech is still available.');
    } finally { if (handle) await handle.close(); }
  }

  async readFile(name) {
    const handle = await fs.promises.open(path.join(this.directory, name), fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0));
    try {
      const stat = await handle.stat();
      if (!stat.isFile() || stat.size > MAX_BYTES) throw new Error('Invalid snapshot size');
      const data = await handle.readFile({ encoding: 'utf8' });
      if (Buffer.byteLength(data) > MAX_BYTES) throw new Error('Invalid snapshot size');
      const snapshot = decodeSnapshot(JSON.parse(data), this.clock());
      if (name !== `engine-${snapshot.pid}.json`) throw new Error('Observer process mismatch');
      return snapshot;
    } finally { await handle.close(); }
  }

  async poll() {
    if (this.pending) { await this.pending; return this.snapshot; }
    this.pending = this.scan();
    try { await this.pending; return this.snapshot; } finally { this.pending = null; }
  }

  async scan() {
    let sessions = [], invalid = 0;
    try {
      const entries = (await fs.promises.readdir(this.directory, { withFileTypes: true }))
        .filter(entry => entry.isFile() && /^engine-[0-9]+\.json$/.test(entry.name));
      // Old process snapshots must not prevent a later detector launch from connecting.
      const dated = await Promise.allSettled(entries.map(async entry => ({ name: entry.name,
        stat: await fs.promises.stat(path.join(this.directory, entry.name), { bigint: true }) })));
      const recent = dated.filter(result => result.status === 'fulfilled').map(result => result.value)
        .sort((left, right) => left.stat.mtimeNs === right.stat.mtimeNs
          ? (left.stat.ctimeNs === right.stat.ctimeNs ? 0 : left.stat.ctimeNs > right.stat.ctimeNs ? -1 : 1)
          : left.stat.mtimeNs > right.stat.mtimeNs ? -1 : 1).slice(0, 32);
      const names = new Set(recent.map(entry => entry.name));
      for (const name of this.cache.keys()) if (!names.has(name)) this.cache.delete(name);
      const results = await Promise.allSettled(recent.map(async entry => {
        // High-resolution change times prevent same-size snapshot replacements
        // from hitting the cache on filesystems with coarse mtime granularity.
        const key = `${entry.stat.mtimeNs}:${entry.stat.ctimeNs}:${entry.stat.size}:${entry.stat.ino}`;
        const cached = this.cache.get(entry.name);
        if (cached?.key === key) return cached.snapshot;
        const snapshot = await this.readFile(entry.name);
        this.cache.set(entry.name, { key, snapshot });
        return snapshot;
      }));
      sessions = results.filter(result => result.status === 'fulfilled').map(result => result.value);
      invalid = results.length - sessions.length;
    } catch (error) {
      if (error.code !== 'ENOENT') invalid++;
    }
    sessions.sort((left, right) => Date.parse(right.updated_at) - Date.parse(left.updated_at));
    const fresh = session => this.clock() - Date.parse(session.updated_at) <= FRESH_MS;
    const active = sessions.filter(fresh);
    // Follow only a session change caused by our own acknowledged Start or Clear Memory.
    const transition = this.commandTransition;
    if (transition) {
      const replacement = sessions.find(item => item.pid === transition.pid && item.control?.id === transition.controlId
        && item.control.results.some(result => result.id === transition.id && result.outcome === 'requested'));
      if (replacement) {
        if (this.selected === transition.sessionId) this.selected = replacement.session_id;
        this.commandTransition = null;
      } else if (this.clock() > transition.deadline) this.commandTransition = null;
    }
    // A remote Start may rotate the owned backend's session too. Follow only
    // the same process/control with a matching acknowledged bot request.
    const previous=this.snapshot?.session;
    if(this.selectedOwner?.session_id!==this.selected)this.selectedOwner=null;
    if(this.selected&&previous?.session_id===this.selected&&previous.host?.managed){
      this.selectedOwner={session_id:this.selected,pid:previous.pid,controlId:previous.control?.id};
    }
    const owner=this.selectedOwner;
    if(this.selected&&owner){
      const replacement=active.find(item=>item.session_id!==this.selected&&item.pid===owner.pid
        &&item.control?.id===owner.controlId&&item.host?.managed&&item.control.results.some(result=>
          result.action==='start'&&result.outcome==='requested'&&item.control.bot?.events.some(event=>
            event.id===result.id&&event.route==='/start'&&event.http_status===200
            &&Date.parse(event.timestamp)>=Date.parse(item.started_at))));
      if(replacement){this.selected=replacement.session_id;this.selectedOwner={...owner,session_id:this.selected};}
    }

    const sources = sessions.map(session => ({ session_id: session.session_id, pid: session.pid, origin: session.origin,
      fresh: fresh(session), engine_state: session.engine_state })).sort((left, right) => left.pid - right.pid);
    let session = this.selected ? sessions.find(item => item.session_id === this.selected) : null;
    let connection, message;
    if (this.selected && !session) {
      connection = 'unavailable'; message = 'The selected detector feed is unavailable';
    } else if (!this.selected && active.length > 1) {
      connection = 'ambiguous'; message = 'Several detector feeds are active; choose a process';
    } else {
      session ||= active[0] || sessions[0] || null;
      connection = session ? (fresh(session) ? 'connected' : 'stale') : (invalid ? 'invalid' : 'waiting');
      message = ({ connected: 'Local observer feed connected', stale: 'Feed is stale; showing the last snapshot',
        invalid: 'Observer snapshot could not be read', waiting: 'Waiting for an observer-enabled detector' })[connection];
    }
    this.snapshot = { connection, message, selected: this.selected, sources, session: session || null };
    const signature = JSON.stringify({ connection, selected: this.selected,
      sources, session: session && [session.session_id, session.revision] });
    if (signature !== this.signature) {
      this.signature = signature;
      this.onChange(this.snapshot);
    }
  }

  start() {
    if (this.timer) return;
    this.poll();
    this.timer = setInterval(() => this.poll(), this.interval);
    this.timer.unref();
  }

  stop() { clearInterval(this.timer); this.timer = null; }
}

module.exports = { EngineFeedReader, decodeSnapshot, feedDirectory, FRESH_MS, DEFAULT_POLL_INTERVAL_MS };
