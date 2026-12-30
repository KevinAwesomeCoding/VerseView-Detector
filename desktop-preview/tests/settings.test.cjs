'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), os = require('node:os'), path = require('node:path');
const policy = require('../src/settings-policy.js');
const { EngineCommands } = require('../engine-commands.cjs');
const values = { language: 'English', stt_engine: 'deepgram', dual_stt_enabled: false,
  secondary_language: null, secondary_stt_engine: 'deepgram', mic_index: 0,
  bible_translation: 'KJV', remote_url: 'http://127.0.0.1:50010/control.html' };
test('settings boundary allows only typed non-secret fields', () => {
  assert.deepEqual(policy.validatePatch({ mic_index: 2, dual_stt_enabled: true }), { mic_index: 2, dual_stt_enabled: true });
  assert.deepEqual(policy.validatePatch({ mic_device_key: 'system-default' }), { mic_device_key: 'system-default' });
  assert.deepEqual(policy.validatePatch({confidence:.9,manual_confirm:false,verify:true,verse_interrupt:true,spoken_numeral_mode:true,smart_amen:false}),
    {confidence:.9,manual_confirm:false,verify:true,verse_interrupt:true,spoken_numeral_mode:true,smart_amen:false});
  assert.deepEqual(policy.validatePatch({auto_clear_verse:false,auto_clear_verse_seconds:90}),{auto_clear_verse:false,auto_clear_verse_seconds:90});
  for(const seconds of [0,4,3601,60.5,'60'])assert.throws(()=>policy.validatePatch({auto_clear_verse_seconds:seconds}));
  for (const patch of [{ api_key: 'private' }, { manual_confirm: 'false' }, { confidence: NaN }, { confidence: .49 }, { confidence: true }, { confidence: 1.01 }, { mic_index: true }, { mic_index: -1 },
    { changes: {} }, { language: [] }, { stt_engine: 'unknown' }, { bible_translation: 'bad' }]) {
    assert.throws(() => policy.validatePatch(patch));
  }
});
test('Discord transcript sharing is explicit, typed, and off by default',()=>{
 assert.equal(policy.decode({revision:'a'.repeat(32),values,devices:[]}).values.discord_log_include_transcripts,false);
 assert.deepEqual(policy.validatePatch({discord_log_include_transcripts:true}),{discord_log_include_transcripts:true});
 assert.throws(()=>policy.validatePatch({discord_log_include_transcripts:'yes'}));
});
test('per-stream recognition models accept only reviewed Deepgram choices and provider defaults',()=>{
 assert.deepEqual(policy.validatePatch({stt_model:'nova-2',secondary_stt_model:'nova-3'}),{stt_model:'nova-2',secondary_stt_model:'nova-3'});
 assert.throws(()=>policy.validatePatch({stt_model:'arbitrary-model'}));
 const decoded=policy.decode({revision:'a'.repeat(32),values:{...values,stt_model:'nova-2'},devices:[]});
 assert.equal(decoded.values.stt_model,'nova-2');
});
test('Gladia V2 processing region is explicit, validated, and requires confirmation',()=>{
 const decoded=policy.decode({revision:'a'.repeat(32),values:{...values,stt_engine:'gladia'},devices:[]});
 assert.equal(decoded.values.gladia_region,'eu1');
 assert.equal(decoded.values.gladia_region_confirmed,false);
 assert.deepEqual(policy.validatePatch({gladia_region:'us1',gladia_region_confirmed:true}),{gladia_region:'us1',gladia_region_confirmed:true});
 assert.throws(()=>policy.validatePatch({gladia_region:'ap1'}));
 assert.throws(()=>policy.validatePatch({gladia_region_confirmed:'yes'}));
});
test('settings URLs exclude secrets, file schemes and malformed ports', () => {
  for (const url of ['file:///tmp/a', 'http://user:password@host/', 'http://host/?token=private',
    'http://host/#private', 'http://host:0/', 'http://host:99999/', 'http://bad host/']) {
    assert.throws(() => policy.validatePatch({ remote_url: url }), url);
  }
  for (const url of ['https://computer.local/control.html', 'http://[::1]:50010/control.html']) {
    assert.equal(policy.validatePatch({ remote_url: url }).remote_url, url);
  }
});
test('settings decoder drops arbitrary fields and invalid URLs', () => {
  const decoded = policy.decode({ revision: 'a'.repeat(32), values: { ...values, api_key: 'private', remote_url: 'http://u:private@host' },
    audio_status: { primary: { level_dbfs: -32, has_frames: true, age_seconds: .2, api_key: 'private' } },
    apply_effects: { pending: true, status: 'reconnecting', streams: ['primary', 'secret-role'], message: 'Reconnecting selected stream.', api_key: 'private' },
    devices: [{ id: 0, label: 'Test microphone', api_key: 'private' }] });
  assert.equal(decoded.values.remote_url, '');
  assert.deepEqual(decoded.apply_effects.streams, ['primary']);
  assert.equal(decoded.apply_effects.pending, true);
  assert.equal(decoded.apply_effects.status, 'reconnecting');
  assert.deepEqual(decoded.audio_status.primary, { level_dbfs: -32, has_frames: true, age_seconds: .2 });
  assert.equal(JSON.stringify(decoded).includes('private'), false);
  assert.equal(policy.decode({ revision: '../../settings', values, devices: [] }), null);
});
test('supported provider options depend on language', () => {
  assert.equal(policy.providersFor('ml').includes('deepgram'), false);
  assert.equal(policy.providersFor('ml').includes('gcp'), true);
  assert.equal(policy.providersFor('hi').includes('assemblyai_pro'), false);
  assert.equal(policy.providersFor('multi').includes('assemblyai_multilingual'), true);
  assert.equal(policy.providersFor('multi').includes('gladia'), false);
  assert.equal(policy.providersFor('ml').includes('azure'), true);
  assert.equal(policy.providersFor('ml').includes('ai4bharat'), true);
  assert.equal(policy.providersFor('en').includes('azure'), true);
  assert.equal(policy.providersFor('hi').includes('azure'), false);
});
test('provider verification is limited to operator-reported language combinations',()=>{
 assert.equal(policy.providerIsReported('en','deepgram'),true);
 assert.equal(policy.providerIsReported('ml','gcp'),true);
 assert.equal(policy.providerIsReported('ml','sarvam'),true);
 assert.equal(policy.providerIsReported('en','gladia'),false);
 assert.equal(policy.providerIsReported('hi','deepgram'),false);
});
function setup(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'vv-settings-boundary-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  const session = { pid: 100, session_id: 'a'.repeat(32), updated_at: new Date().toISOString(),
    control: { id: 'b'.repeat(32), state: 'stopped', actions: ['start', 'save_settings'],
      settings: { revision: 'c'.repeat(32), values, devices: [] } } };
  const snapshot = { session, connection: 'connected' };
  const inbox = path.join(directory, `control-100-${session.control.id}`); fs.mkdirSync(inbox);
  return { session, snapshot, inbox, client: new EngineCommands({ directory, poll: async () => snapshot }) };
}
test('settings requests carry exact host/session/revision and bounded changes', async t => {
  const f = setup(t);
  const result = await f.client.submit(f.session.session_id, 'save_settings', undefined,
    { revision: f.session.control.settings.revision, changes: { mic_index: 2 } });
  const request = JSON.parse(fs.readFileSync(path.join(f.inbox, `command-${result.id}.json`)));
  assert.equal(result.outcome, 'submitted');
  assert.equal(request.settings_revision, f.session.control.settings.revision);
  assert.deepEqual(request.changes, { mic_index: 2 });
});
test('running, stale, read-only and changed settings reject submission without writes', async t => {
  const f = setup(t), update = { revision: f.session.control.settings.revision, changes: { mic_index: 2 } };
  f.session.control.state = 'running'; f.session.control.actions = ['save_settings'];
  const liveSave = await f.client.submit(f.session.session_id, 'save_settings', undefined, update);
  assert.equal(JSON.parse(fs.readFileSync(path.join(f.inbox, `command-${liveSave.id}.json`))).action, 'save_settings');
  fs.rmSync(path.join(f.inbox, `command-${liveSave.id}.json`));
  f.session.control.state = 'stopped'; f.snapshot.connection = 'stale';
  await assert.rejects(f.client.submit(f.session.session_id, 'save_settings', undefined, update));
  f.snapshot.connection = 'connected'; f.session.control.actions = ['start'];
  await assert.rejects(f.client.submit(f.session.session_id, 'save_settings', undefined, update));
  f.session.control.actions = ['save_settings']; update.revision = 'd'.repeat(32);
  await assert.rejects(f.client.submit(f.session.session_id, 'save_settings', undefined, update));
  assert.deepEqual(fs.readdirSync(f.inbox), []);
});

test('watcher settings expose setup while Off and strictly bound developer tuning',()=>{
 assert.deepEqual(policy.validatePatch({watcher_enabled:false,watcher_provider:'local',watcher_window_lines:12}),{watcher_enabled:false,watcher_provider:'local',watcher_window_lines:12});
 for(const value of [{watcher_enabled:'yes'},{watcher_provider:'bad'},{watcher_batch_interval:0},{watcher_cooldown:NaN},{watcher_window_lines:1.5},{watcher_passive_confidence:1.1}])assert.throws(()=>policy.validatePatch(value));
 const decoded=policy.decode({revision:'a'.repeat(32),devices:[],values:{...values,watcher_enabled:false,watcher_provider:'local',watcher_api_key:'PRIVATE'}});
 assert.equal(decoded.values.watcher_provider,'local');assert.equal(decoded.values.watcher_enabled,false);assert.equal(JSON.stringify(decoded).includes('PRIVATE'),false);
});
test('AI ONWARDS continuation fields are typed, bounded and keep credentials outside settings',()=>{
 const patch={onwards_mode:'auto',onwards_provider:'deepseek',onwards_model:'deepseek-flash',onwards_transcript_preference:'english_preferred',onwards_interval:3,onwards_timeout:60,onwards_max_advances:40,onwards_requests_per_minute:10,onwards_max_requests:180,onwards_instructions:'Prefer clear readings.'};
 assert.deepEqual(policy.validatePatch(patch),patch);
 for(const value of [{onwards_mode:'always'},{onwards_provider:'fallback'},{onwards_timeout:91},{onwards_interval:.5},{onwards_instructions:'x'.repeat(2001)},{onwards_endpoint:'http://public.example/v1'},{onwards_deepseek_api_key:'secret'},{onwards_freepi_authorization_ref:'x'.repeat(241)},{onwards_freepi_authorization_ref:'bad\nref'}])assert.throws(()=>policy.validatePatch(value));
 assert.equal(policy.validatePatch({onwards_freepi_authorization_ref:'Agreement 2026-01'}).onwards_freepi_authorization_ref,'Agreement 2026-01');
 const packet=policy.decode({revision:'a'.repeat(32),devices:[],values:{...values,onwards_mode:'auto',onwards_provider:'deepseek',onwards_deepseek_api_key:'PRIVATE'}});
 assert.equal(packet.values.onwards_provider,'deepseek');assert.equal(packet.values.onwards_freepi_authorization_ref,'');assert.equal(JSON.stringify(packet).includes('PRIVATE'),false);
});
test('FreePI role acknowledgment rolls up the selected roles',()=>{
 assert.equal(policy.freepiActive({outline_provider:'freepi'}),true);
 assert.equal(policy.freepiActive({outline_provider:'inherit',onwards_provider:'inherit'}),false);
 assert.equal(policy.freepiAckComplete({watcher_provider:'freepi',freepi_watcher_data_ack:true}),true);
 assert.equal(policy.freepiAckComplete({watcher_provider:'freepi',freepi_watcher_data_ack:false}),false);
 assert.equal(policy.freepiAckComplete({watcher_provider:'groq',freepi_watcher_data_ack:false}),true);
 assert.equal(policy.freepiAckComplete({outline_provider:'freepi',freepi_outline_data_ack:true,summary_provider:'freepi',freepi_summary_data_ack:false}),false);
});
test('FreePI access UI keeps one consent control, one role acknowledgment and hides the authorization reference for personal use',()=>{
 const source=fs.readFileSync(path.join(__dirname,'..','src','settings.js'),'utf8');
 assert.match(source,/data-freepi-consent/);
 assert.match(source,/data-freepi-role-ack/);
 assert.equal(source.includes("toggle('onwards_freepi_terms_reviewed'"),false);
 assert.equal(source.includes("toggle('onwards_freepi_external_consent'"),false);
 assert.equal(source.includes("toggle('freepi_watcher_data_ack'"),false);
 assert.equal(source.includes('data-detector-setting="onwards_freepi_terms_reviewed"'),false);
 assert.match(source,/values\.onwards_freepi_use_basis==='written_authorization'\?text\('onwards_freepi_authorization_ref'/);
});
