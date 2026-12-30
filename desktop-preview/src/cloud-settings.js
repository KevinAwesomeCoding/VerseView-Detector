(() => {
  'use strict';
  const policy=window.cloudPolicy,root=document.getElementById('verseview-prototype');
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const copy=v=>JSON.parse(JSON.stringify(v));
  const labels={verse:'Verse detection and semantic checks',watcher:'English context watcher',watcher_malayalam:'Malayalam context watcher',outline:'Live outline',summary:'Sermon summaries'};
  const autoLabels={verse:'Verse detection and semantic verification',onwards:'AI ONWARDS continuation',watcher:'Contextual watcher (English and Malayalam streams)',translation:'Malayalam to English helper',outline:'Live outline',summary:'Sermon summary'};
  const autoDataScope={verse:'reference candidates and a bounded speech excerpt',onwards:'a bounded recent speech excerpt and the current/next verse text',watcher:'a bounded live transcript window and recent reference context',translation:'the selected Malayalam text for translation',outline:'the longer accumulated sermon transcript and current outline',summary:'the complete available transcript from each active stream plus detected references'};
  const credentialLabels={groq_api_key:'Groq API key',gemini_api_key:'Gemini API key',cloudflare_api_token:'Cloudflare API token',cloudflare_account_id:'Cloudflare account ID',openrouter_api_key:'OpenRouter API key',deepgram_api_key:'Deepgram speech key',sarvam_api_key:'Sarvam API key',sarvam_api_key_backup:'Sarvam backup speech key',assemblyai_api_key:'AssemblyAI API key',gladia_api_key:'Gladia API key'};
  let draft=null;
  const dirty=()=>draft&&JSON.stringify(draft.values)!==JSON.stringify(draft.base);
  const refresh=()=>root.dispatchEvent(new Event('preview:observer'));
  function sync(snapshot){
    const c=snapshot.session?.control,s=c?.settings,cloud=policy.decode(s?.cloud);
    if(!cloud){draft=null;return;}
    if(!draft||draft.host!==c.id)draft={host:c.id,revision:s.revision,base:copy(cloud),values:copy(cloud),notice:'',pending:null,conflict:false};
    const result=c.results.find(r=>r.id===draft.pending?.id);
    if(result){draft.pending=null;draft.notice=result.reason;if(result.outcome==='saved'){draft.base=copy(cloud);draft.values=copy(cloud);draft.revision=s.revision;draft.conflict=false;}}
    if(s.revision!==draft.revision){if(dirty()||hasCredentials())draft.conflict=true;else{draft.base=copy(cloud);draft.values=copy(cloud);draft.revision=s.revision;}}
  }
  function hasCredentials(){return [...root.querySelectorAll('[data-cloud-credential]')].some(e=>!!e.value);}
  function routeStatus(snapshot){const rows=snapshot.session?.host?.ai_routes||{};const entries=Object.entries(rows);if(!entries.length)return '<p class="vv-caption">No AI Auto request has run in this session.</p>';return `<ul class="vv-caption">${entries.map(([role,s])=>`<li>${esc(role)}: ${esc(s.provider||'unavailable')}${s.model?` · ${esc(s.model)}`:''}${s.endpoint?` · endpoint ${esc(s.endpoint)}`:''} · ${esc(s.message||s.kind||'status')}${s.fallback_from?` · fallback from ${esc(s.fallback_from)} (${esc(s.fallback_reason||'eligible failure')})`:''}${s.budget?` · local rolling estimate ${Number(s.budget.requests_remaining)||0} requests, ${Number(s.budget.tokens_remaining)||0} tokens remaining${s.budget.rolling_reset_at?`; local estimate resets about ${new Date(s.budget.rolling_reset_at*1000).toLocaleTimeString()}`:'; provider reset unknown'}${s.budget.reported_requests_remaining!=null?`; server reported ${Number(s.budget.reported_requests_remaining)} requests remaining`:''}`:''}</li>`).join('')}</ul>`;}
  function autoPanel(v,locked){return `<details ${v.auto_roles.length?'open':''}><summary>AI Auto · per-feature provider priorities</summary><p class="vv-caption">Auto is off for existing installs. Select a feature and up to two free model routes in priority order. Each selected feature/provider needs its own text-sharing acknowledgment. Fixed saved routes keep working when Auto is off. Auto never routes speech audio.</p><p class="vv-caption">Before selection, verify that each account really has free access and stays within its terms. These confirmations are local and do not test or change billing.</p>${Object.keys(policy.ceilings).map(p=>`<label class="vv-settings-dual"><input type="checkbox" data-cloud-confirm="${p}" ${v.confirmed.includes(p)?'checked':''} ${locked?'disabled':''}> I verified this ${esc(p)} account's free entitlement and limits</label>`).join('')}${policy.autoRoles.map(role=>{const selected=v.auto_routes[role]||[],providers=[...new Set(selected.map(x=>x.split('|')[0]))];return `<fieldset class="vv-settings-group"><legend><label><input type="checkbox" data-auto-role="${role}" ${v.auto_roles.includes(role)?'checked':''} ${locked?'disabled':''}> ${autoLabels[role]}</label></legend><div class="vv-settings-grid"><label>Priority 1<select data-auto-model="${role}.0" ${locked?'disabled':''}><option value="">Choose a free or local model</option>${policy.autoModels.map(x=>`<option value="${esc(x)}" ${selected[0]===x?'selected':''}>${x==='local|configured'?'Local LLM · configured local role model':`${esc(x.replace('|',' · '))} · catalog listed, app quality unverified`}</option>`).join('')}</select></label><label>One fallback priority<select data-auto-model="${role}.1" ${locked?'disabled':''}><option value="">No fallback</option>${policy.autoModels.map(x=>`<option value="${esc(x)}" ${selected[1]===x?'selected':''}>${x==='local|configured'?'Local LLM · configured local role model':`${esc(x.replace('|',' · '))} · catalog listed, app quality unverified`}</option>`).join('')}</select></label></div><p class="vv-caption">Selected providers: ${providers.length?providers.map(esc).join(', '):'none'}. Routing checks only these ordered choices, with at most one fallback on eligible transient failures. Existing local-only settings block cloud candidates.</p>${providers.map(p=>`<label class="vv-settings-dual"><input type="checkbox" data-auto-permission="${role}|${p}" ${v.auto_permissions.includes(`${role}|${p}`)?'checked':''} ${locked?'disabled':''}> I authorize ${p==='local'?'local processing on this computer':`${esc(p)} to receive ${esc(autoDataScope[role])}; review its provider terms and account limits first.`}</label>`).join('')}${providers.includes('gemini')?`<p class="vv-caption">Gemini eligibility requires that this is professional/business use; the app is not directed to or likely accessed by people under 18; the API project has no active billing and remains on unpaid quota; the account region permits it; and this text contains no sensitive, confidential or personal information. Google may review unpaid prompts and responses and use them to improve products. Read the <a href="https://ai.google.dev/gemini-api/terms" target="_blank" rel="noopener noreferrer">official Gemini API terms</a>.</p><label class="vv-settings-dual"><input type="checkbox" data-gemini-eligible="${role}" ${v.gemini_eligible_roles.includes(role)?'checked':''} ${locked?'disabled':''}> I confirm every Gemini condition above for this feature</label>`:''}</fieldset>`;}).join('')}<p class="vv-caption">OpenRouter uses exact free model IDs, denies provider data collection, requests zero data retention, and disables OpenRouter-side fallback. Those controls depend on the selected provider honoring its published settings. OpenRouter says providers have separate logging/training policies and does not claim third-party policies are definitive. Read its <a href="https://openrouter.ai/docs/guides/privacy/data-collection" target="_blank" rel="noopener noreferrer">data collection</a> and <a href="https://openrouter.ai/docs/guides/privacy/provider-logging" target="_blank" rel="noopener noreferrer">provider logging</a> docs. Reported account quota may differ from the local safety ceiling.</p></details>`;}
  function error(){
    if(!draft)return '';
    try{
      const {credentials,...v}=draft.values;policy.validate(v);
      if(v.enabled&&Object.values(v.routes).some(r=>!v.confirmed.includes(r.split('|')[0])))return 'Confirm the free account for each selected provider before enabling free-only routing.';
      return '';
    }catch{return 'Check the Drive download URL and numeric limits. Limits can only be lowered.';}
  }
  function editable(s){return s.connection==='connected'&&s.session?.host?.managed&&['stopped','running'].includes(s.session.control.state)&&s.session.control.actions.includes('save_settings');}
  function render(snapshot,advanced=window.previewShell.isDeveloper?.()===true){
    sync(snapshot);
    if(!draft||!snapshot.session?.host?.managed)return '';
    const v=draft.values,locked=!editable(snapshot)||!!draft.pending;
    const select=(role,options)=>`<label>${labels[role]}<select data-cloud-route="${role}" ${locked?'disabled':''}>${options.map(pair=>{const retired=policy.retired.includes(pair);return `<option value="${esc(pair)}" ${v.routes[role]===pair?'selected':''}>${esc(pair.replace('|',' · '))}${retired?' · retired; select a replacement':''}</option>`;}).join('')}</select></label>`;
    if(!advanced)return `<section class="vv-detector-settings" aria-label="Provider connections"><h2>Provider connections</h2><p class="vv-caption">${v.enabled?'Free-only AI routing is enabled.':'Using your saved AI routing.'} Speech providers have separate allowances. Saved keys are hidden; leave a field blank to keep it. Settings apply prospectively after save.</p>${routeStatus(snapshot)}<form data-cloud-form novalidate>${autoPanel(v,locked)}<div class="vv-settings-grid">${policy.credentials.map(k=>`<label>${credentialLabels[k]} · ${v.credentials[k]?'Configured':'Missing'}<input type="password" autocomplete="new-password" spellcheck="false" maxlength="512" data-cloud-credential="${k}" placeholder="Enter replacement to update" ${locked?'disabled':''}></label>`).join('')}</div><details><summary>Sync from Google Drive</summary><label>Drive download link<input type="url" autocomplete="off" spellcheck="false" maxlength="2048" data-cloud-sync value="${esc(v.sync_url)}" ${locked?'disabled':''}></label><p class="vv-caption">Loads supported credentials. Your speech and presentation settings stay as saved.</p></details><p class="vv-caption" role="status" data-cloud-status>${esc(draft.conflict?'Settings changed elsewhere. Reload before saving.':draft.pending?'Saving…':draft.notice||error()||'Provider changes are saved prospectively.')}</p><div class="vv-control-actions"><button class="vv-btn vv-btn-primary" type="submit" data-cloud-save ${locked||draft.conflict||error()||(!dirty()&&!hasCredentials())?'disabled':''}>Save connections</button><button class="vv-btn" type="button" data-cloud-reload ${draft.pending?'disabled':''}>Reload</button></div></form></section>`;
    return `<section class="vv-panel vv-detector-settings" aria-label="Cloud providers"><div class="vv-panel-head"><h2>Cloud providers</h2><span class="vv-badge">${v.enabled?'Free-only routing':'Legacy routing'}</span></div>
      <p class="vv-caption">Changes are saved while listening and apply on the next engine start. Free-only routing never switches to a paid model. Speech transcription still uses your selected speech provider and its separate allowance.</p>
      ${routeStatus(snapshot)}<form data-cloud-form novalidate>
        ${autoPanel(v,locked)}
        <label class="vv-settings-dual"><input type="checkbox" data-cloud-enabled ${v.enabled?'checked':''} ${locked?'disabled':''}> Use free-only cloud routing</label>
        <p class="vv-caption">Turning this off restores the existing provider configuration, which may use credits. No account or billing plan is changed here.</p>
        <div class="vv-settings-grid">${Object.entries(policy.routes).map(([r,a])=>select(r,a)).join('')}</div>
        <details><summary>Account confirmations and credentials</summary>
          <p class="vv-caption">Confirm each account is on its free plan. Saved keys are never shown. Leave replacement fields empty to keep existing credentials. Saving does not test a provider or start listening.</p>
          ${Object.keys(policy.ceilings).map(p=>`<label class="vv-settings-dual"><input type="checkbox" data-cloud-confirm="${p}" ${v.confirmed.includes(p)?'checked':''} ${locked?'disabled':''}> I have verified my ${esc(p)} account's free plan</label>`).join('')}
          <div class="vv-settings-grid">${policy.credentials.map(k=>`<label>${credentialLabels[k]} · ${v.credentials[k]?'Configured':'Missing'}<input type="password" autocomplete="new-password" spellcheck="false" maxlength="512" data-cloud-credential="${k}" placeholder="Enter replacement to update" ${locked?'disabled':''}></label>`).join('')}</div>
        </details>
        <details><summary>Free usage limits</summary>
          <p class="vv-caption">These are local safety ceilings, not extra provider quota. Requests and tokens are shared across features and streams. The router keeps a proportional 10% reserve of configured capacity for live verse checks and ONWARDS before optional tasks. Cloudflare's shared free allocation is 10,000 neurons/day; this app leaves 1,000 unspent. Exact provider account limits can be lower.</p>
          <div class="vv-settings-grid"><label>Minimum watcher interval across both streams (seconds)<input type="number" min="10" max="300" data-cloud-gap value="${v.watcher_min_gap}" ${locked?'disabled':''}></label>
          ${Object.entries(policy.ceilings).map(([p,caps])=>Object.entries(caps).map(([k,cap])=>`<label>${esc(p)} · ${k==='rpd'?'requests':'tokens'} per rolling 24 hours<input type="number" min="1" max="${cap}" data-cloud-limit="${p}.${k}" value="${v.limits[p][k]}" ${locked?'disabled':''}></label>`).join('')).join('')}</div>
        </details>
        <details open><summary>Drive credential sync</summary><p class="vv-caption">Use the download link for your existing Drive JSON. Sync pulls supported credentials at backend launch or when you click Sync now below. Provider routes stay local. Clear the link to disable startup sync.</p>
          <label>Drive download URL<input type="url" autocomplete="off" spellcheck="false" maxlength="2048" data-cloud-sync value="${esc(v.sync_url)}" placeholder="https://drive.google.com/uc?export=download&amp;id=…" ${locked?'disabled':''}></label>
        </details>
        <p class="vv-caption" role="status" data-cloud-status>${esc(draft.conflict?'Settings changed elsewhere. Reload before saving.':draft.pending?'Saving cloud settings…':draft.notice||error()||'Credentials stay private. Recognition remains stopped.')}</p>
        <div class="vv-control-actions"><button class="vv-btn vv-btn-primary" type="submit" data-cloud-save ${locked||draft.conflict||error()||(!dirty()&&!hasCredentials())?'disabled':''}>Save cloud settings</button><button class="vv-btn" type="button" data-cloud-reload ${draft.pending?'disabled':''}>Reload</button></div>
      </form></section>`;
  }
  function updateAvailability(s){
    sync(s);if(!draft)return;
    const locked=!editable(s)||!!draft.pending;
    for(const e of root.querySelectorAll('[data-cloud-form] input,[data-cloud-form] select'))e.disabled=locked;
    const b=root.querySelector('[data-cloud-save]');if(b)b.disabled=locked||draft.conflict||!!error()||(!dirty()&&!hasCredentials());
  }
  root.addEventListener('input',e=>{
    if(!draft||!e.target.closest('[data-cloud-form]'))return;
    const t=e.target,v=draft.values;
    if(t.dataset.autoRole){v.auto_roles=t.checked?[...new Set([...v.auto_roles,t.dataset.autoRole])]:v.auto_roles.filter(x=>x!==t.dataset.autoRole);if(!t.checked){v.auto_permissions=v.auto_permissions.filter(x=>!x.startsWith(`${t.dataset.autoRole}|`));v.gemini_eligible_roles=v.gemini_eligible_roles.filter(x=>x!==t.dataset.autoRole);}}
    if(t.dataset.autoModel){const [role,pos]=t.dataset.autoModel.split('.');const routes=[...(v.auto_routes[role]||[])];const index=Number(pos);if(t.value){routes[index]=t.value;v.auto_routes[role]=[...new Set(routes.filter(Boolean))].slice(0,2);}else{routes.splice(index,1);v.auto_routes[role]=routes;}const providers=new Set(v.auto_routes[role].map(x=>x.split('|')[0]));v.auto_permissions=v.auto_permissions.filter(x=>!x.startsWith(`${role}|`)||providers.has(x.split('|')[1]));if(!providers.has('gemini'))v.gemini_eligible_roles=v.gemini_eligible_roles.filter(x=>x!==role); }
    if(t.dataset.autoPermission){v.auto_permissions=t.checked?[...new Set([...v.auto_permissions,t.dataset.autoPermission])]:v.auto_permissions.filter(x=>x!==t.dataset.autoPermission);}
    if(t.dataset.geminiEligible){v.gemini_eligible_roles=t.checked?[...new Set([...v.gemini_eligible_roles,t.dataset.geminiEligible])]:v.gemini_eligible_roles.filter(x=>x!==t.dataset.geminiEligible);}
    if(t.hasAttribute('data-cloud-enabled'))v.enabled=t.checked;
    if(t.dataset.cloudRoute)v.routes[t.dataset.cloudRoute]=t.value;
    if(t.dataset.cloudConfirm)v.confirmed=t.checked?[...new Set([...v.confirmed,t.dataset.cloudConfirm])]:v.confirmed.filter(p=>p!==t.dataset.cloudConfirm);
    if(t.hasAttribute('data-cloud-gap'))v.watcher_min_gap=Number(t.value);
    if(t.dataset.cloudLimit){const[p,k]=t.dataset.cloudLimit.split('.');v.limits[p][k]=Number(t.value);}
    if(t.hasAttribute('data-cloud-sync'))v.sync_url=t.value;
    draft.notice='';refresh();
  });
  root.addEventListener('click',e=>{if(e.target.closest('[data-cloud-reload]')&&!draft?.pending){for(const f of root.querySelectorAll('[data-cloud-credential]'))f.value='';draft=null;refresh();}});
  root.addEventListener('submit',async e=>{
    if(!e.target.matches('[data-cloud-form]'))return;e.preventDefault();
    const s=window.previewShell.getObserver();sync(s);
    if(!draft||draft.pending||draft.conflict||!editable(s)||error())return;
    const {credentials:presence,...allValues}=copy(draft.values);
    const values=window.previewShell.isDeveloper?.()===true?allValues:{sync_url:allValues.sync_url,
      auto_roles:allValues.auto_roles,auto_routes:allValues.auto_routes,auto_permissions:allValues.auto_permissions,
      gemini_eligible_roles:allValues.gemini_eligible_roles,confirmed:allValues.confirmed};
    values.credentials=Object.fromEntries([...root.querySelectorAll('[data-cloud-credential]')].filter(f=>f.value).map(f=>[f.dataset.cloudCredential,f.value]));
    try{policy.validate(values);}catch{draft.notice='Check replacement credentials. Spaces and control characters are not allowed.';refresh();return;}
    const owner=draft;owner.pending={id:null};
    for(const f of root.querySelectorAll('[data-cloud-credential]'))f.value='';
    refresh();
    try{const result=await window.verseviewDesktop.saveSettings(s.session.session_id,owner.revision,{cloud_settings:values});if(draft===owner)owner.pending=result;}
    catch{if(draft===owner){owner.pending=null;owner.notice='Cloud settings were not submitted. Check the connection and reload before trying again.';}}
    finally{values.credentials={};refresh();}
  });
  window.cloudSettings=Object.freeze({render,updateAvailability});
})();
