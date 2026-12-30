(() => {
  'use strict';
  const policy = window.settingsPolicy;
  const root = document.getElementById('verseview-prototype');
  const escape = value => String(value ?? '').replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
  let draft = null;
  let latestSnapshot = null;
  let deviceRefreshAt = 0;
  const needsMicConfirmation = () => {
    const settings = latestSnapshot?.session?.control?.settings;
    return !!settings && !draft?.values?.mic_device_key && !!snapshotDeviceKey(draft?.values?.mic_index);
  };
  const changed = () => draft && (policy.fields.some(key => JSON.stringify(draft.values[key]) !== JSON.stringify(draft.base[key])) || needsMicConfirmation());
  function sync(snapshot) {
    latestSnapshot = snapshot;
    const control = snapshot.session?.control, settings = control?.settings;
    if (!settings) return;
    if (!draft || draft.hostId !== control.id) {
      draft = { hostId: control.id, revision: settings.revision, devicesRevision: settings.devices_revision,
        base: { ...settings.values }, values: { ...settings.values }, notice: '', conflict: false, submission: null };
    }
    if (settings.devices_revision && settings.devices_revision !== draft.devicesRevision) {
      draft.devicesRevision = settings.devices_revision;
      if (draft.values.mic_device_key === 'system-default') draft.values.mic_index = settings.values.mic_index;
      if (draft.base.mic_device_key === 'system-default') draft.base.mic_index = settings.values.mic_index;
    }
    const result = control.results.find(item => item.id === draft.submission?.id);
    if (result) {
      draft.submission = null;
      draft.notice = result.reason;
      if (result.outcome === 'saved') {
        draft.base = { ...settings.values }; draft.values = { ...settings.values };
        draft.revision = settings.revision; draft.conflict = false;
      }
    }
    if (settings.revision !== draft.revision) {
      if (changed()) draft.conflict = true;
      else { draft.base = { ...settings.values }; draft.values = { ...settings.values }; draft.revision = settings.revision; draft.conflict = false; }
    }
  }
  function validation(values) {
    if(!Number.isInteger(values.auto_clear_verse_seconds)||values.auto_clear_verse_seconds<5||values.auto_clear_verse_seconds>3600)return 'Choose an auto-clear time from 5 to 3600 seconds.';
    if(!window.sessionPolicy.validRules(values.service_schedule))return 'Use up to 16 valid timetable entries without duplicate day/time slots.';
    if(!window.sessionPolicy.shortcut(values.desktop_panic_shortcut))return 'Use F1–F12, Shift+Escape, or a supported modified shortcut. Quit/debug shortcuts are reserved.';
    if(!window.sessionPolicy.valid('schedule_timezone',values.schedule_timezone))return 'Choose system, UTC or a valid IANA time zone.';
    try {
      policy.validatePatch(values);
      if(values.watcher_passive_confidence>values.watcher_auto_confidence)return 'The watcher suggestion threshold must not exceed its high-confidence threshold.';
      if(values.onwards_provider==='custom'&&(!values.onwards_endpoint||!values.onwards_model))return 'A custom ONWARDS provider needs a validated endpoint and model name.';
      const freepiOn=policy.freepiActive(values);
      if(freepiOn&&!(values.onwards_freepi_terms_reviewed&&values.onwards_freepi_external_consent&&['personal','written_authorization'].includes(values.onwards_freepi_use_basis)))return 'FreePI needs its terms/consent confirmation and an eligible key use basis.';
      if(freepiOn&&values.onwards_freepi_use_basis==='written_authorization'&&!String(values.onwards_freepi_authorization_ref||'').trim())return 'Prior written authorization needs an agreement reference.';
      if(!policy.freepiAckComplete(values))return 'Confirm the FreePI data acknowledgment for the selected roles.';
      if (!policy.providersFor(policy.languages[values.language]).includes(values.stt_engine)) return 'Choose a provider supported for the primary language.';
      if (values.dual_stt_enabled && (!values.secondary_language || !policy.providersFor(values.secondary_language).includes(values.secondary_stt_engine))) return 'Choose a supported secondary language and provider.';
      if ((values.stt_engine === 'gladia' || values.dual_stt_enabled && values.secondary_stt_engine === 'gladia') && values.gladia_region_confirmed !== true) return 'Confirm the Gladia audio processing region before saving or starting.';
      return '';
    } catch { return 'Check the speech and detection settings. Confidence must be 50–100%. Use an HTTP or HTTPS VerseVIEW URL without credentials or query parameters.'; }
  }
  function render(snapshot, surface = 'all') {
    sync(snapshot);
    const settings = snapshot.session?.control?.settings;
    if ((!settings || !draft) && surface === 'speech') return '<section class="vv-panel vv-detector-settings" aria-label="Live speech setup"><h2>Speech setup</h2><p class="vv-caption">Prepare your speech controls without starting listening.</p><button type="button" class="vv-btn" data-consumer-prepare="settings">Prepare speech setup</button></section>';
    const speech = surface !== 'settings', connection = surface !== 'speech';
    if (!settings || !draft) return '<section class="vv-panel vv-detector-settings"><h2>Speech and VerseVIEW settings</h2><p class="vv-caption">Choose Prepare settings above to load your microphone, language and VerseVIEW options. Listening stays stopped.</p></section>';
    const values = draft.values, control = snapshot.session.control;
    const activeValues = settings.active_values;
    const application = settings.apply_effects || {};
    const applicationMessage = application.pending
      ? `Reconnecting ${application.streams?.join(' and ') || 'speech'} stream${application.streams?.length === 1 ? '' : 's'}. Audio may pause briefly; Stop and panic remain available.`
      : application.status === 'recovered' || application.status === 'recovery_required'
        ? application.message || 'A live settings change failed. Check the detector status before retrying.'
        : application.status === 'applied' ? 'Live stream settings applied.' : '';
    const inputMeters = Object.entries(settings.audio_status || {}).map(([role, sample]) => {
      const label = role === 'primary' ? 'Primary input' : 'Secondary input';
      const text = !sample.has_frames ? 'No recent audio frames' : sample.level_dbfs <= -55 ? 'Audio frames received; input is quiet' : 'Audio signal detected';
      return `<label class="vv-caption vv-input-meter">${label}: ${text}${sample.level_dbfs === null ? '' : ` · ${sample.level_dbfs} dBFS`}<meter min="-90" max="0" value="${sample.level_dbfs ?? -90}" aria-label="${label} level"></meter></label>`;
    }).join('');
    const micTest = settings.devices_status?.test;
    const differing = activeValues ? policy.fields.filter(key => JSON.stringify(activeValues[key]) !== JSON.stringify(values[key])) : [];
    const editable = snapshot.connection === 'connected' && ['stopped', 'running'].includes(control.state) && control.actions.includes('save_settings');
    const locked = !editable || !!draft.submission;
    const error = validation(values);
    const options = (items, value) => items.map(([key, label]) => `<option value="${escape(key)}" ${key === value ? 'selected' : ''}>${escape(label)}</option>`).join('');
    const select = (key, label, items, disabled = false) => `<label>${label}<select data-detector-setting="${key}" ${locked || disabled ? 'disabled' : ''}>${options(items, values[key])}</select></label>`;
    const groupedSelect = (key,label,items,disabled=false,isReported=()=>false) => {
      const reported=items.filter(([value])=>isReported(value)),unverified=items.filter(([value])=>!isReported(value));
      const group=(title,rows)=>rows.length?`<optgroup label="${title}">${options(rows,values[key])}</optgroup>`:'';
      return `<label>${label}<select data-detector-setting="${key}" ${locked||disabled?'disabled':''}>${group('Verified · operator-reported combinations',reported)}${group('Unverified combinations',unverified)}</select></label>`;
    };
    const languageItems=Object.keys(policy.languages).map(name=>[name,name]);
    const providerKey=role=>role==='primary'?values.stt_engine:values.secondary_stt_engine;
    const testedLanguage=(role,name)=>policy.providerIsReported(policy.languages[name],providerKey(role));
    const providerSelect=(role,language)=>{
      const key=role==='primary'?'stt_engine':'secondary_stt_engine';
      return groupedSelect(key,role==='primary'?'Primary speech provider':'Secondary speech provider',
        policy.providersFor(language).map(id=>[id,policy.providers[id]]),role==='secondary'&&!values.dual_stt_enabled,
        id=>policy.providerIsReported(language,id));
    };
    const modelControl = (key, provider, language) => provider === 'deepgram'
      ? groupedSelect(key, 'Recognition model', [['nova-3','Nova-3'],...(language==='en'||language==='hi'?[['nova-2','Nova-2']]:[])])
      : `<p class="vv-caption vv-model-status">Recognition model: ${escape(({assemblyai_pro:'Universal-3 Pro',assemblyai_multilingual:'Universal-3 Multilingual',sarvam:'Saaras v3',local_whisper:'Local Whisper default',gcp:'Google Cloud default',gladia:'Gladia Solaria-3',azure:'Azure Speech realtime',ai4bharat:'IndicConformer local'})[provider]||'Provider default')} · fixed by the current integration${policy.providerIsReported(language,provider)?' · Verified: operator reports this language/provider combination in use':' · Unverified for this language/provider combination'}.</p>`;
    const toggle = (key, label, description) => `<label class="vv-detection-option"><span><input type="checkbox" data-detector-setting="${key}" ${values[key] ? 'checked' : ''} ${locked ? 'disabled' : ''}> ${label}</span><span class="vv-caption">${description}</span></label>`;
    const number=(key,label,min,max,step=1)=>`<label>${label}<input type="number" data-detector-setting="${key}" min="${min}" max="${max}" step="${step}" value="${escape(values[key])}" ${locked?'disabled':''}></label>`;
    const text=(key,label,placeholder='')=>`<label>${label}<input type="text" data-detector-setting="${key}" maxlength="240" placeholder="${escape(placeholder)}" value="${escape(values[key] ?? '')}" ${locked?'disabled':''}></label>`;
    const watcher=connection?`<fieldset class="vv-detection-settings"><legend>Verse suggestions / AI watcher</legend>${toggle('watcher_enabled','Enable verse suggestions','Looks for implied passages in final speech. Every suggestion needs your explicit Display action; speech detection continues independently.')}<div class="vv-settings-grid">${select('watcher_provider','Watcher provider',Object.entries(policy.watcherProviders))}</div><p class="vv-caption">${settings.cloud?.enabled?'Your free cloud profile controls the actual English and Malayalam routes. The provider above is retained for use when that profile is off.':'Uses the selected provider and its existing configured fallback. Local AI setup is below; advanced tuning is in Developer Mode.'} Suggestions expire after 90 seconds and never display themselves.</p>${window.previewShell.isDeveloper?.()?`<details><summary>Watcher tuning</summary><div class="vv-settings-grid">${number('watcher_batch_interval','Batch interval (seconds)',1,300,.1)}${number('watcher_auto_confidence','High-confidence threshold',0,1,.01)}${number('watcher_passive_confidence','Suggestion threshold',0,1,.01)}${number('watcher_window_lines','Context window (lines)',1,100)}${number('watcher_window_seconds','Context window (seconds)',5,600)}${number('watcher_cooldown','Repeated suggestion cooldown (seconds)',0,3600)}</div><p class="vv-caption">Both confidence bands require approval. Existing free cloud budgets and minimum call spacing still apply.</p></details>`:''}</fieldset>`:'';
    const freepiSelected=policy.freepiRoleAcks.filter(([route])=>values[route]==='freepi');
    const freepiRoleAck=freepiSelected.length?`<label class="vv-detection-option"><span><input type="checkbox" data-freepi-role-ack ${policy.freepiAckComplete(values)?'checked':''} ${locked?'disabled':''}> I am authorized to submit the selected FreePI role contexts</span><span class="vv-caption">Applies to: ${escape(freepiSelected.map(([route])=>route.replace('_provider','')).join(', '))}.</span></label>`:'';
    const freepiRoles=connection?`<fieldset class="vv-detection-settings"><legend>FreePI access</legend><div class="vv-settings-grid">${select('outline_provider','Live outline provider',[['inherit','Use existing outline route'],['freepi','FreePI (separate opt-in)']])}${select('summary_provider','Sermon summary provider',[['inherit','Use existing summary route'],['freepi','FreePI (separate opt-in)']])}</div><details class="vv-caption"><summary>FreePI data notice and terms</summary><p>FreePI sends the Watcher bounded live transcript context, Outline the growing sermon transcript plus current outline, and Summary potentially both full transcripts and detected references. FreePI may retain prompts, use them for training, share excerpts with ad partners, and license or sell API traces. FreePI is hosted, not a local bridge. Review the <a href="https://freepi.ai/terms" target="_blank" rel="noopener noreferrer">Terms</a> and <a href="https://freepi.ai/docs/ads-and-privacy" target="_blank" rel="noopener noreferrer">Privacy and Ads notice</a>. No role is enabled by default, and cloud-profile routing is unchanged.</p></details>${policy.freepiActive(values)?`<div class="vv-settings-grid"><label class="vv-detection-option"><span><input type="checkbox" data-freepi-consent ${values.onwards_freepi_terms_reviewed&&values.onwards_freepi_external_consent?'checked':''} ${locked?'disabled':''}> I reviewed FreePI's terms/privacy and completed FreePI's own consent</span><span class="vv-caption">VerseView records this confirmation only; it never accepts FreePI consent for you.</span></label>${select('onwards_freepi_use_basis','Key use basis',[['unset','Not confirmed'],['personal','Genuine personal use by the keyholder'],['written_authorization','Prior written authorization for other use']])}${values.onwards_freepi_use_basis==='written_authorization'?text('onwards_freepi_authorization_ref','Written authorization reference','Required for church or organization use; do not enter a key.'):''}</div>${freepiRoleAck}`:''}</fieldset>`:'';
    const onwards=connection?`<fieldset class="vv-detection-settings"><legend>AI ONWARDS continuation</legend><p class="vv-caption">Auto monitors fresh speech after an accepted single verse. It advances only when a bounded classifier finds strong, quoted evidence for the next verse. The chain expires after 60 seconds without an advance. Existing worship, hold, approval and delivery guards still apply.</p><div class="vv-settings-grid">${select('onwards_mode','Continuation mode',[['auto','Auto'],['explicit','Explicit only'],['off','Off'],['suggest','Suggest (approval required)']])}${select('onwards_provider','Continuation provider',[['inherit','Use existing verse AI route'],['auto','AI Auto (requires ONWARDS Auto route)'],['groq','Groq'],['cerebras','Cerebras'],['mistral','Mistral'],['local','Local LLM'],['deepseek','DeepSeek API'],['freepi','Freepi (separate opt-in)'],['custom','OpenAI-compatible custom endpoint']])}${select('onwards_transcript_preference','Transcript stream',[['english_preferred','Prefer English; use another stream when unavailable'],['primary_only','Primary stream only'],['either','Either stream']])}${number('onwards_interval','Minimum check interval (seconds)',1,60,1)}${number('onwards_timeout','Provider timeout (seconds)',10,90)}${number('onwards_max_advances','Maximum advances per session',1,200)}${number('onwards_requests_per_minute','Request limit per minute',1,60)}${number('onwards_max_requests','Maximum requests per session',1,1000)}<label>Model name<input data-detector-setting="onwards_model" maxlength="160" value="${escape(values.onwards_model)}" ${locked?'disabled':''}></label><label>Custom endpoint<input type="url" data-detector-setting="onwards_endpoint" maxlength="512" value="${escape(values.onwards_endpoint)}" ${locked?'disabled':''}></label><label class="vv-settings-url">Optional matching instructions<textarea data-detector-setting="onwards_instructions" maxlength="2000" ${locked?'disabled':''}>${escape(values.onwards_instructions)}</textarea></label></div><p class="vv-caption">The timeout applies to direct and inherited model clients. The existing free cloud profile keeps its own transport deadline.</p><p class="vv-caption">Mode and limits apply immediately. Provider or mode changes cancel in-flight continuation work; the next eligible accepted verse starts a fresh monitor. Credentials are entered in Connections and remain hidden.</p></fieldset>`:'';
    const defaultDevice = settings.devices.find(item => item.is_default);
    const devices = [['system-default', defaultDevice ? `Follow system default (${defaultDevice.label})` : 'Follow system default (unavailable)'],
      ...settings.devices.map(item => [item.stable_id, item.label])];
    const micSelectionKey = values.mic_device_key || snapshotDeviceKey(values.mic_index, settings);
    if (!micSelectionKey) devices.unshift(['', 'Choose an available microphone']);
    if (values.mic_device_key && !devices.some(([key]) => key === values.mic_device_key)) {
      devices.unshift([values.mic_device_key, `Unavailable microphone (${values.mic_index})`]);
    }
    return `<section class="vv-panel vv-detector-settings" aria-label="${surface === 'speech' ? 'Live speech setup' : 'Detector speech and connection settings'}"><div class="vv-panel-head"><h2>${surface === 'speech' ? 'Speech setup' : surface === 'settings' ? 'Microphone and VerseVIEW' : 'Speech and VerseVIEW settings'}</h2><span class="vv-badge">${editable ? (control.state === 'running' ? 'Listening' : 'Engine stopped') : 'Read only'}</span></div>
      <p class="vv-caption">${control.state === 'running' ? `Listening with ${differing.length} saved setting${differing.length === 1 ? '' : 's'} different from the active session. Detection controls affect future speech. Microphone and changed speech providers reconnect only their affected streams while this session stays active. VerseVIEW, integrations and schedule settings apply when next used; Auto Save Notes applies on the next Stop.` : 'Saved settings are used on the next Start.'} ${surface === 'speech' ? 'Use Settings for microphone, credentials and VerseVIEW connection.' : snapshot.session?.host?.managed ? "Provider credentials and sync are in Connections below; model tuning is available in Developer Mode." : "Credentials and advanced options remain in the detector window."}</p>
      <form data-detector-settings-form novalidate><div class="vv-settings-grid">
        ${connection ? `<label>Microphone<select data-detector-setting="mic_device_key" ${locked ? 'disabled' : ''}>${options(devices, micSelectionKey)}</select></label><button type="button" class="vv-btn" data-refresh-mics ${snapshot.connection !== 'connected' || !control.actions.includes('refresh_devices') ? 'disabled' : ''}>Refresh microphones</button>${control.state === 'stopped' && control.actions.includes('test_microphone') ? `<button type="button" class="vv-btn" data-test-mic ${snapshot.connection !== 'connected' || !micSelectionKey || values.mic_index < 0 ? 'disabled' : ''}>Test microphone briefly</button>` : ''}<p class="vv-caption" data-device-status>${escape(settings.devices_status?.message || 'Device status: ' + (settings.devices_status?.status || 'unknown'))}</p><p class="vv-caption">Pinned devices never switch silently. Follow system default is an explicit opt-in. Changing microphones closes the old capture before opening the selection; both active streams reconnect when dual STT is on.</p>${control.state === 'running' ? inputMeters : escape(micTest?.message || '')}
        ${select('bible_translation', 'Bible translation', policy.bibles.map(value => [value, value]))}` : ''}
        ${speech ? `${groupedSelect('language', 'Primary language',languageItems,false,name=>testedLanguage('primary',name))}
        ${providerSelect('primary',policy.languages[values.language])}
        ${values.stt_engine==='azure'||values.dual_stt_enabled&&values.secondary_stt_engine==='azure'?`<label>Azure Speech resource region<input type="text" maxlength="64" autocomplete="off" data-detector-setting="azure_speech_region" value="${escape(values.azure_speech_region||'')}" ${locked?'disabled':''}><span class="vv-caption">Use the region shown on your Azure Speech resource. English and Malayalam are supported.</span></label>`:''}
        ${values.stt_engine==='ai4bharat'||values.dual_stt_enabled&&values.secondary_stt_engine==='ai4bharat'?`<label>AI4Bharat local .nemo model path<div class="vv-settings-grid"><input type="text" maxlength="1024" autocomplete="off" data-detector-setting="ai4bharat_model_path" value="${escape(values.ai4bharat_model_path||'')}" ${locked?'disabled':''}><button type="button" class="vv-btn" data-pick-ai4bharat-model ${locked?'disabled':''}>Choose model file</button></div><span class="vv-caption">Malayalam only. Requires a separately installed NeMo ASR environment and the locally downloaded model. No model is downloaded or sent to a service. <a href="https://huggingface.co/ai4bharat/indicconformer_stt_ml_hybrid_ctc_rnnt_large" target="_blank" rel="noreferrer">Model card and access terms</a>.</span></label>`:''}
        ${modelControl('stt_model',values.stt_engine,policy.languages[values.language])}
        <label class="vv-settings-dual"><input type="checkbox" data-detector-setting="dual_stt_enabled" ${values.dual_stt_enabled ? 'checked' : ''} ${locked ? 'disabled' : ''}> Enable a second speech stream</label><span></span>
        ${groupedSelect('secondary_language','Secondary language',['en','ml','hi'].map(code=>[code,Object.keys(policy.languages).find(name=>policy.languages[name]===code)]),!values.dual_stt_enabled,code=>policy.providerIsReported(code,providerKey('secondary')))}
        ${providerSelect('secondary',values.secondary_language||'en')}
        ${values.dual_stt_enabled ? modelControl('secondary_stt_model',values.secondary_stt_engine,values.secondary_language) : ''}` : ''}
        ${speech&&(values.stt_engine==='gladia'||values.dual_stt_enabled&&values.secondary_stt_engine==='gladia')?`${select('gladia_region','Gladia audio processing region',[['eu1','EU · eu1'],['us1','US · us1']])}<label class="vv-detection-option"><span><input type="checkbox" data-detector-setting="gladia_region_confirmed" ${values.gladia_region_confirmed?'checked':''} ${locked?'disabled':''}> Confirm Gladia will process audio in the ${values.gladia_region==='us1'?'United States':'EU'} region</span><span class="vv-caption">Existing Gladia settings did not identify the V2 region. Review this choice before Start; audio is not automatically moved between regions.</span></label>`:''}
        ${connection ? `<label class="vv-settings-url">VerseVIEW control URL<input type="url" autocomplete="off" spellcheck="false" maxlength="512" data-detector-setting="remote_url" value="${escape(values.remote_url)}" ${locked ? 'disabled' : ''}></label>` : ''}
      </div>${connection ? `<fieldset class="vv-detection-settings"><legend>Detection behavior</legend><p class="vv-caption">Detection switches apply to references detected after saving. Keep the current session active; Stop and panic remain available.</p><div class="vv-settings-grid"><label>Confidence threshold (%)<input type="number" min="50" max="100" step="0.1" data-detector-setting="confidence" value="${escape(Number((values.confidence * 100).toFixed(4)))}" ${locked ? 'disabled' : ''}><span class="vv-caption">Lower-confidence references can ask for approval. This is detection confidence, not microphone volume.</span></label>
      ${toggle('manual_confirm', 'Require manual confirmation', 'Ask before sending low-confidence detections. Clear, high-confidence references may still send automatically. When off, low-confidence detections are suppressed.')}
      ${toggle('verify', 'Require verification (hear twice)', 'The normal detection path waits for a second detection. Explicit high-confidence fast-path references can bypass this check.')}
      ${toggle('verse_interrupt', 'Verse Interrupt', 'Hold eligible verses for the spoken reading. A new reference cancels the pending verse; it expires after 60 seconds.')}
      ${toggle('spoken_numeral_mode', 'Spoken Numeral Mode', 'Interpret shorthand such as “John three seventeen” as John 3:17, without requiring the word verse.')}
      ${toggle('smart_amen', 'Smart Amen', 'Prayer wording such as “Let us pray” can clear the presentation. Listening and the app stay open.')}${toggle('auto_clear_verse', 'Auto-clear displayed verse', 'After the last verse is displayed, clear it if no new verse appears. Listening and the app stay open.')}${number('auto_clear_verse_seconds','Clear after (seconds)',5,3600)}</div></fieldset>` : ''}${watcher}${onwards}${freepiRoles}${connection?window.connectionTools?.settings(values,locked,snapshot)||'':''}${connection?window.sessionSetup?.settings(values,locked,snapshot)||'':''}${connection?`<fieldset class="vv-detection-settings"><legend>Session saving</legend>${toggle('auto_save_notes','Automatically generate and save sermon notes on Stop','A change saved while listening affects the next Stop. Normal Stop and closing while listening save the full captured transcript first, then request notes with the configured summary provider. Emergency saves and crash checkpoints stay AI-free. Provider failures retain the transcript; completed notes and save locations are in Sermon notes.')}</fieldset>`:''}<p class="vv-caption">${surface === 'speech' ? 'Speech and microphone changes replace only affected streams; listening, transcript history and Stop controls remain available.' : snapshot.session?.host?.managed ? "If a microphone is missing, refresh devices and choose an available input. A stream reconnect can show a brief audio gap." : "The device list refreshes while settings are open. A stream reconnect can show a brief audio gap."} Saving does not open a microphone or test the connection.</p>
      <p class="vv-caption vv-settings-message" role="status" aria-live="polite" data-settings-status>${escape(draft.conflict ? 'Settings changed elsewhere. Reload to review the latest values before saving.' : draft.submission ? 'Saving settings; waiting for the detector to acknowledge.' : applicationMessage || draft.notice || error || (needsMicConfirmation() ? 'Confirm and save the selected microphone before Start. This prevents an old device index from selecting different hardware.' : changed() ? 'Unsaved changes.' : 'No unsaved changes.'))}</p>
      <div class="vv-control-actions"><button type="submit" class="vv-btn vv-btn-primary" data-save-settings ${locked || !changed() || draft.conflict || error ? 'disabled' : ''}>Save settings</button><button type="button" class="vv-btn" data-reload-settings ${draft.submission ? 'disabled' : ''}>Reload settings</button></div></form></section>`;
  }
  function updateAvailability(snapshot) {
    sync(snapshot);
    const control = snapshot.session?.control;
    const locked = snapshot.connection !== 'connected' || !['stopped', 'running'].includes(control?.state)
      || !control?.settings || !control.actions.includes('save_settings') || !!draft?.submission;
    for (const field of root.querySelectorAll('[data-detector-setting]')) {
      field.disabled = locked || (['secondary_language', 'secondary_stt_engine', 'secondary_stt_model'].includes(field.dataset.detectorSetting) && !draft?.values.dual_stt_enabled);
    }
    for (const field of root.querySelectorAll('[data-freepi-consent],[data-freepi-role-ack]')) field.disabled = locked;
    for(const field of root.querySelectorAll('[data-schedule-field],[data-schedule-add],[data-schedule-remove],[data-schedule-reset],[data-shortcut-reset]'))field.disabled=locked||(field.hasAttribute('data-schedule-add')&&draft?.values.service_schedule.length>=16);
    const button = root.querySelector('[data-save-settings]');
    if (button) button.disabled = locked || !draft || !changed() || draft.conflict || !!validation(draft.values);
  }
  function syncControls() {
    if (!draft) return;
    for (const element of root.querySelectorAll('[data-detector-setting]')) {
      const key = element.dataset.detectorSetting;
      const value = key === 'mic_device_key'
        ? draft.values.mic_device_key || snapshotDeviceKey(draft.values.mic_index)
        : draft.values[key];
      if (element.type === 'checkbox') element.checked = value;
      else if (element !== document.activeElement) element.value = key === 'confidence' ? String(Number((value * 100).toFixed(4))) : value === null ? 'en' : String(value);
    }
    for (const element of root.querySelectorAll('[data-freepi-consent]')) element.checked = !!(draft.values.onwards_freepi_terms_reviewed && draft.values.onwards_freepi_external_consent);
    for (const element of root.querySelectorAll('[data-freepi-role-ack]')) element.checked = policy.freepiAckComplete(draft.values);
  }
  function snapshotDeviceKey(id, settings = latestSnapshot?.session?.control?.settings) {
    return settings?.devices?.find(device => device.id === id)?.stable_id || '';
  }
  function requestDeviceRefresh() {
    const snapshot = window.previewShell.getObserver(), control = snapshot.session?.control;
    if (snapshot.connection !== 'connected' || !control?.actions?.includes('refresh_devices')) return;
    deviceRefreshAt = Date.now();
    window.verseviewDesktop.operator(snapshot.session.session_id, 'refresh_devices', {}).catch(() => {});
  }
  function refresh() { root.dispatchEvent(new Event('preview:observer')); }
  root.addEventListener('input', event => {
    if(event.target.matches('[data-schedule-field]')&&draft){
      const e=event.target,i=Number(e.dataset.scheduleIndex),key=e.dataset.scheduleField;
      draft.values.service_schedule=draft.values.service_schedule.map((r,k)=>k===i?{...r,[key]:key==='day'?Number(e.value):e.value}:r);draft.notice='';refresh();return;
    }
    if (event.target.matches('[data-freepi-consent],[data-freepi-role-ack]') && draft && window.previewShell.getMode() === 'observer') {
      const element = event.target;
      if (element.matches('[data-freepi-consent]')) {
        draft.values.onwards_freepi_terms_reviewed = element.checked;
        draft.values.onwards_freepi_external_consent = element.checked;
      } else {
        for (const [route, ack] of policy.freepiRoleAcks) if (draft.values[route] === 'freepi') draft.values[ack] = element.checked;
      }
      draft.notice = ''; refresh(); return;
    }
    const element = event.target;
    if (!element.matches('[data-detector-setting]') || !draft || window.previewShell.getMode() !== 'observer') return;
    const key = element.dataset.detectorSetting;
    draft.values[key] = element.type === 'checkbox' ? element.checked : key === 'confidence' ? Number(element.value) / 100 : (key === 'mic_index' || key==='rate' || element.type==='number') ? Number(element.value) : element.value;
    if (key === 'mic_device_key') {
      const selected = key === 'mic_device_key' && element.value !== 'system-default'
        ? latestSnapshot?.session?.control?.settings?.devices?.find(device => device.stable_id === element.value) : null;
      if (selected) draft.values.mic_index = selected.id;
      else if (element.value === 'system-default') {
        const currentDefault = latestSnapshot?.session?.control?.settings?.devices?.find(device => device.is_default);
        draft.values.mic_index = currentDefault?.id ?? -1;
      }
    }
    draft.notice = '';
    if (key === 'dual_stt_enabled' && draft.values[key] && !draft.values.secondary_language) draft.values.secondary_language = 'en';
    if (key === 'dual_stt_enabled' && !draft.values[key]) draft.values.secondary_language = null;
    if (key === 'gladia_region') draft.values.gladia_region_confirmed = false;
    if (key === 'language' || key === 'secondary_language' || key === 'dual_stt_enabled') {
      const role = key === 'language' ? 'stt_engine' : 'secondary_stt_engine';
      const allowed = policy.providersFor(key === 'language' ? policy.languages[draft.values.language] : draft.values.secondary_language || 'en');
      if (!allowed.includes(draft.values[role])) draft.values[role] = allowed[0];
    }
    if (key === 'stt_engine' || key === 'secondary_stt_engine') {
      const modelKey=key==='stt_engine'?'stt_model':'secondary_stt_model';
      draft.values[modelKey]=draft.values[key]==='deepgram'?(draft.values[modelKey]==='nova-2'?'nova-2':'nova-3'):'auto';
    }
    if (key === 'language' && draft.values.language !== 'English' && draft.values.language !== 'Hindi' && draft.values.stt_model === 'nova-2') draft.values.stt_model='nova-3';
    if (key === 'secondary_language' && !['en','hi'].includes(draft.values.secondary_language) && draft.values.secondary_stt_model === 'nova-2') draft.values.secondary_stt_model='nova-3';
    refresh();
  });
  root.addEventListener('focusin', event => {
    if (event.target.matches('[data-detector-setting="mic_device_key"]')) requestDeviceRefresh();
  });
  window.addEventListener?.('focus', requestDeviceRefresh);
  document.addEventListener?.('visibilitychange', () => { if (!document.hidden) requestDeviceRefresh(); });
  root.addEventListener('click', async event => {
    if(event.target.closest('[data-pick-ai4bharat-model]')){
      try{const selected=await window.verseviewDesktop.chooseAi4BharatModel();if(selected&&draft){draft.values.ai4bharat_model_path=selected;draft.notice='';refresh();}}
      catch(error){if(draft)draft.notice=error.message;refresh();}
      return;
    }
    if(draft&&!draft.submission){
      const b=event.target.closest('[data-schedule-add],[data-schedule-remove],[data-schedule-reset],[data-shortcut-reset]');
      if(b&&!b.disabled){
        if(b.hasAttribute('data-schedule-add'))draft.values.service_schedule=[...draft.values.service_schedule,{day:0,time:'09:00',language:'English'}];
        if(b.hasAttribute('data-schedule-remove'))draft.values.service_schedule=draft.values.service_schedule.filter((_,i)=>i!==Number(b.dataset.scheduleRemove));
        if(b.hasAttribute('data-schedule-reset'))draft.values.service_schedule=JSON.parse(JSON.stringify(window.sessionPolicy.defaults.service_schedule));
        if(b.hasAttribute('data-shortcut-reset'))draft.values.desktop_panic_shortcut='Shift+Escape';
        draft.notice='';refresh();return;
      }
    }
    const refreshButton = event.target.closest('[data-refresh-mics]');
    if (refreshButton && !refreshButton.disabled) {
      const snapshot = window.previewShell.getObserver();
      try { await window.verseviewDesktop.operator(snapshot.session.session_id, 'refresh_devices', {}); }
      catch (error) { draft.notice = error.message; }
      refresh(); return;
    }
    const testButton = event.target.closest('[data-test-mic]');
    if (testButton && !testButton.disabled) {
      const snapshot = window.previewShell.getObserver(), values = snapshot.session?.control?.settings?.values;
      try { await window.verseviewDesktop.operator(snapshot.session.session_id, 'test_microphone',
        { mic_index: values.mic_index, mic_device_key: values.mic_device_key || snapshotDeviceKey(values.mic_index) }); }
      catch (error) { draft.notice = error.message; }
      refresh(); return;
    }
    if (!event.target.closest('[data-reload-settings]') || draft?.submission) return;
    draft = null; refresh();
  });
  root.addEventListener('submit', async event => {
    if (!event.target.matches('[data-detector-settings-form]')) return;
    event.preventDefault();
    const snapshot = window.previewShell.getObserver();
    sync(snapshot);
    if (!draft || draft.submission || draft.conflict || validation(draft.values) || !changed()
      || snapshot.connection !== 'connected' || !['stopped', 'running'].includes(snapshot.session?.control?.state)) return;
    const changes = Object.fromEntries(policy.fields.filter(key => JSON.stringify(draft.values[key]) !== JSON.stringify(draft.base[key])).map(key => [key, draft.values[key]]));
    if (needsMicConfirmation()) changes.mic_device_key = snapshotDeviceKey(draft.values.mic_index);
    const owner = draft;
    owner.submission = { id: null }; refresh();
    try {
      const result = await window.verseviewDesktop.saveSettings(snapshot.session.session_id, owner.revision, changes);
      owner.submission = result;
      setTimeout(() => {
        if (owner.submission?.id === result.id) {
          sync(window.previewShell.getObserver());
          if (owner.submission?.id === result.id) { owner.submission = null; owner.notice = 'Save outcome unknown. Check or reload the detector settings before trying again.'; }
          refresh();
        }
      }, 12000);
    } catch (error) { owner.submission = null; owner.notice = error.message; }
    refresh();
  });
  if (typeof setInterval === 'function') setInterval(() => {
    const snapshot = window.previewShell.getObserver();
    if (!root.isConnected || !root.querySelector('[data-refresh-mics]') || snapshot.connection !== 'connected'
      || !['running', 'stopped'].includes(snapshot.session?.control?.state)
      || !snapshot.session?.control?.actions?.includes('refresh_devices') || Date.now() - deviceRefreshAt < 2800) return;
    requestDeviceRefresh();
  }, 3000);
  window.detectorSettings = Object.freeze({ render, syncControls, updateAvailability });
})();
