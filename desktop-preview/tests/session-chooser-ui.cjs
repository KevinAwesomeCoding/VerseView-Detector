'use strict';
// Offline Electron acceptance with a frozen QA backend and synthetic speech only.
const { _electron }=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),tmp=fs.mkdtempSync(path.join(os.tmpdir(),'vv-session-chooser-'));
const source=path.join(tmp,'source'),tag=`session-chooser-${process.pid}`;fs.mkdirSync(source);
fs.writeFileSync(path.join(source,'settings.json'),JSON.stringify({language:'English',stt_engine:'deepgram',deepgram_api_key:'SYNTHETIC',dual_stt_enabled:false,mic_index:0,remote_url:'http://127.0.0.1:50010/control.html',bible_translation:'KJV',confidence:.75,manual_confirm:true,verify:false,llm_enabled:false,auto_save_notes:false,auto_start:false,settings_sync_url:''}));
(async()=>{
 let app,profile;const errors=[];
 try{
  app=await _electron.launch({args:[root],env:{...process.env,VV_PREVIEW_TEST_PROFILE:'1',VV_PREVIEW_TEST_PROFILE_TAG:tag,VV_BACKEND_VERIFY:'1',VV_BACKEND_SOURCE_PROFILE:source,VV_OBSERVER_TEST_DIRECTORY:path.join(tmp,'empty')}});
  const page=await app.firstWindow();page.on('pageerror',error=>errors.push(error.message));
  profile=await app.evaluate(({app})=>app.getPath('userData'));
  await page.locator('[data-consumer-prepare="settings"]').click();
  await page.waitForFunction(()=>window.previewShell.getObserver().session?.control?.actions.includes('start'));
  const startCount=()=>page.evaluate(()=>window.previewShell.getObserver().session.control.results.filter(row=>row.action==='start').length);
  await page.locator('[data-consumer-prepare="start"]').click();await page.locator('dialog[open]').waitFor();
  assert.equal(await page.evaluate(()=>window.previewShell.getObserver().session.control.state),'stopped');assert.equal(await startCount(),0);
  await page.locator('[data-operator="close"]').click();await page.locator('dialog[open]').waitFor({state:'hidden'});
  assert.equal(await page.evaluate(()=>window.previewShell.getObserver().session.control.state),'stopped');assert.equal(await startCount(),0);
  await page.locator('[data-consumer-prepare="start"]').click();await page.locator('dialog[open]').waitFor();
  const initialControl=await page.evaluate(()=>window.previewShell.getObserver().session.control.id);
  await page.locator('[data-operator="new-listen"]').click();
  try{await page.waitForFunction(()=>window.previewShell.getObserver().session?.control?.state==='running',null,{timeout:60000});}catch(error){console.error(JSON.stringify(await page.evaluate(initial=>{const s=window.previewShell.getObserver().session;return{session:s?.session_id,control:s?.control?.id,initialControl:initial,state:s?.control?.state,results:s?.control?.results,notice:document.querySelector('dialog[open]')?.innerText};},initialControl),null,2));throw error;}
  await page.locator('dialog[open]').waitFor({state:'hidden'});assert.equal(await startCount(),1);
  const runningSession=await page.evaluate(()=>window.previewShell.getObserver().session.session_id);
  assert.match(await page.locator('[data-speech-stream="primary"]').innerText(),/Deepgram.*nova-3.*Verified · operator-reported language\/provider; model unverified/s);
  assert.equal(await page.locator('[data-add-stream]').count(),1);
  assert.equal(await page.locator('[data-edit-stream]').count(),1);
  await page.locator('[data-edit-stream="primary"]').click();
  assert.equal(await page.evaluate(()=>document.activeElement?.dataset?.detectorSetting),'language');
  assert.equal(await page.locator('[data-detector-setting="stt_engine"] optgroup[label^="Verified"]').count(),1);
  await page.locator('[data-add-stream]').click();
  assert.equal(await page.locator('[data-detector-setting="dual_stt_enabled"]').isChecked(),true);
  await page.locator('[data-detector-setting="secondary_language"]').selectOption('en');
  await page.locator('[data-detector-setting="secondary_stt_engine"]').selectOption('deepgram');
  await page.locator('[data-detector-setting="secondary_stt_model"]').selectOption('nova-2');
  await page.locator('[data-save-settings]').click();
  try{await page.waitForFunction(previous=>{const s=window.previewShell.getObserver().session;return s?.session_id===previous&&s.config.streams.secondary.enabled&&s.config.streams.secondary.provider==='deepgram'&&s.config.streams.secondary.model==='nova-2'&&s.control.settings.values.secondary_stt_model==='nova-2';},runningSession,{timeout:60000});}catch(error){console.error(JSON.stringify(await page.evaluate(previous=>{const s=window.previewShell.getObserver().session;return{previous,session:s?.session_id,streams:s?.config?.streams,values:s?.control?.settings?.values,apply:s?.control?.settings?.apply_effects,results:s?.control?.results,notice:document.querySelector('[data-settings-status]')?.textContent};},runningSession),null,2));throw error;}
  assert.equal(await page.locator('[data-add-stream]').count(),0);assert.equal(await page.locator('[data-edit-stream]').count(),2);
  await page.getByRole('button',{name:'Full transcript',exact:true}).click();assert.equal(await page.locator('[data-edit-stream]').count(),2);
  await page.getByRole('button',{name:'Focus',exact:true}).click();await page.locator('[data-edit-stream="secondary"]').click();
  assert.equal(await page.evaluate(()=>document.activeElement?.dataset?.detectorSetting),'secondary_language');
  assert.equal(await page.evaluate(()=>window.previewShell.getObserver().session.config.streams.primary.model),'nova-3');
  await page.locator('[data-live-stop]').filter({visible:true}).first().click();await page.waitForFunction(()=>window.previewShell.getObserver().session.control.state==='stopped',null,{timeout:60000});
  await page.evaluate(async()=>{const s=window.previewShell.getObserver().session;await window.verseviewDesktop.operator(s.session_id,'save_session',{});});
  await page.waitForFunction(()=>window.previewShell.getObserver().session.control.operator.library.rows.some(row=>row.kind==='session'),null,{timeout:30000});
  await page.locator('[data-operator="open"]').filter({visible:true}).click();await page.locator('dialog[open]').waitFor();
  await page.locator('[data-operator="preview"]').filter({visible:true}).first().click();
  await page.waitForFunction(()=>Boolean(window.previewShell.getObserver().session.control.operator.library.selected?.resumable));
  const before=await startCount();await page.locator('[data-operator="resume-listen"]').dblclick();
  await page.waitForFunction(()=>window.previewShell.getObserver().session.control.state==='running',null,{timeout:60000});
  await page.locator('dialog[open]').waitFor({state:'hidden'});assert.equal(await startCount(),before+1);assert.deepEqual(errors,[]);
  console.log(JSON.stringify({result:'PASS',manualStartOpensChooser:true,browseDoesNotStart:true,newSessionStartsOnce:true,resumeStartsOnce:true,dualStreamSetupAndEdit:true,realMicrophone:'UNVERIFIED'}));
 }finally{if(app)await app.close();if(profile&&path.basename(profile)===tag&&path.basename(path.dirname(profile))==='QA')fs.rmSync(profile,{recursive:true,force:true});fs.rmSync(tmp,{recursive:true,force:true});}
})().catch(error=>{console.error(error);process.exitCode=1;});
