'use strict';
// Frozen QA backend, synthetic speech, fake browser/providers. Never a microphone test.
const { _electron }=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),output=path.join(root,'test-results');fs.mkdirSync(output,{recursive:true});
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'vv-operator-ui-')),source=path.join(tmp,'source');fs.mkdirSync(source);
fs.writeFileSync(path.join(source,'settings.json'),JSON.stringify({language:'English',stt_engine:'deepgram',deepgram_api_key:'SYNTHETIC-ONLY',sarvam_api_key:'SYNTHETIC-ONLY',dual_stt_enabled:true,secondary_language:'ml',secondary_stt_engine:'sarvam',mic_index:0,remote_url:'http://127.0.0.1:50010/control.html',bible_translation:'KJV',confidence:.75,manual_confirm:true,verify:false,llm_enabled:false,auto_save_notes:false,auto_start:false,settings_sync_url:''}));
(async()=>{
 let application,page,pid,qaProfile;const tag=`operator-tools-${process.pid}`,errors=[],checks=[];
 try{
  application=await _electron.launch({executablePath:process.env.PREVIEW_EXECUTABLE||require('electron'),args:process.env.PREVIEW_EXECUTABLE?[]:[root],env:{...process.env,VV_PREVIEW_TEST_PROFILE:'1',VV_PREVIEW_TEST_PROFILE_TAG:tag,VV_BACKEND_VERIFY:'1',VV_BACKEND_SOURCE_PROFILE:source,VV_OBSERVER_TEST_DIRECTORY:path.join(tmp,'empty')}});
  page=await application.firstWindow();page.on('pageerror',e=>errors.push(e.message));
  qaProfile=await application.evaluate(({app})=>app.getPath('userData'));assert.equal(path.basename(qaProfile),tag);const profile=path.join(qaProfile,'Backend');assert.equal(fs.existsSync(profile),false);
  await page.evaluate(()=>localStorage.clear());await page.reload();
  await page.waitForFunction(()=>window.previewShell.getObserver().session?.control?.operator,{timeout:30000});
  assert.equal(await page.evaluate(()=>window.previewShell.getObserver().session.control.state),'stopped');
  pid=await page.evaluate(()=>window.previewShell.getBackend().pid);
  const state=await page.evaluate(()=>window.previewShell.getBackend());assert.equal(state.frozen,true);assert.equal(state.guiImported,false);assert.equal(state.verification,true);
  const tools=()=>page.locator('[data-operator]');const click=async action=>{
    let button=page.locator(`[data-operator="${action}"]`).filter({visible:true});
    if(['pin','worship','save'].includes(action)&&!await button.isVisible()){
      await page.locator('[data-control-menu] summary').click();
      button=page.locator(`[data-operator="${action}"]`).filter({visible:true});
      await button.waitFor({state:'visible'});
    }
    await button.click();
  };
  const startThroughChooser=async()=>{
    await page.locator('[data-consumer-prepare="start"]').click();
    await page.locator('dialog[open]').waitFor();
    assert.equal(await page.evaluate(()=>window.previewShell.getObserver().session.control.state),'stopped');
    await page.locator('[data-operator="new-listen"]').click();
    await page.waitForFunction(()=>window.previewShell.getObserver().session.control.state==='running',null,{timeout:60000});
    await page.locator('dialog[open]').waitFor({state:'hidden'});
  };
  await click('pin');
  const nativePin=await application.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].isAlwaysOnTop());
  assert.equal(JSON.parse(fs.readFileSync(path.join(qaProfile,'window-preferences.json'),'utf8')).alwaysOnTop,true);
  await page.waitForFunction(value=>document.querySelector('[data-operator="pin"]')?.getAttribute('aria-pressed')===String(value),nativePin);
  if(nativePin){await click('pin');await page.waitForFunction(()=>document.querySelector('[data-operator="pin"]')?.getAttribute('aria-pressed')==='false');assert.equal(await application.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].isAlwaysOnTop()),false);}
  checks.push(nativePin?'Native Always on top readback toggles both ways; Detector window only.':'Pin request persisted and UI matches native readback; this Win32 Electron runner did not enable native topmost state.');
  await click('worship');await page.waitForFunction(()=>window.previewShell.getObserver().session.control.operator.worship);
  assert.equal(JSON.parse(fs.readFileSync(path.join(profile,'operator-state.json'))).worship,true);
  await page.evaluate(async()=>{const s=window.previewShell.getObserver().session;await window.verseviewDesktop.editOutline(s.session_id,s.control.outline.revision,'Saved operator note');});
  await page.waitForFunction(()=>window.previewShell.getObserver().session.control.outline.text==='Saved operator note');
  await startThroughChooser();
  await page.waitForFunction(()=>window.previewShell.getObserver().session.delivery_events.some(e=>e.reference==='John 3:17'&&e.stage==='worship'));
  assert.equal(await page.evaluate(()=>window.previewShell.getObserver().session.delivery_events.some(e=>e.outcome==='COMMAND_ACCEPTED')),false);
  assert.ok(await page.locator('[data-speech-stream="secondary"]').innerText());
  await page.waitForFunction(()=>window.previewShell.getObserver().session.control.operator.library.rows.some(r=>r.reason==='autosave'),{timeout:30000});
  await page.locator('[data-live-stop]').first().click();await page.waitForFunction(()=>window.previewShell.getObserver().session.control.state==='stopped'&&window.previewShell.getObserver().session.control.operator.library.rows.length>0);
  checks.push('Worship survives Start configuration: bilingual synthetic speech and detections continue, all presentation suppressed. Rolling autosave and normal Stop preserve bilingual originals and the edited outline in library records.');
  await click('open');await page.locator('dialog[open]').waitFor();await page.locator('[data-operator="preview"]').filter({hasText:'Resumable session'}).first().click();
  await page.waitForFunction(()=>window.previewShell.getObserver().session.control.operator.library.selected?.secondary.includes('യോഹന്നാൻ'));
  assert.match(await page.locator('.vv-session-reader').innerText(),/യോഹന്നാൻ/);
  assert.doesNotMatch(await page.locator('.vv-session-reader').innerText(),/Saved operator note/);
  await page.locator('[data-operator="preview"]').filter({hasText:'before new session'}).first().click();
  await page.waitForFunction(()=>window.previewShell.getObserver().session.control.operator.library.selected?.outline==='Saved operator note');
  assert.match(await page.locator('.vv-session-reader').innerText(),/Saved operator note/);
  await page.screenshot({path:path.join(output,'operator-sessions.png')});
  await application.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(660,620));
  assert.equal(await page.locator('.vv-session-dialog').evaluate(d=>d.scrollWidth<=d.clientWidth+2),true);
  await page.screenshot({path:path.join(output,'operator-sessions-narrow.png')});
  await page.keyboard.press('Escape');await page.locator('.vv-session-dialog').waitFor({state:'hidden'});
  await page.waitForFunction(()=>document.activeElement?.dataset.operator==='open',null,{timeout:5000});
  await application.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(1180,880));
  checks.push('Compact Saved sessions popup reads bilingual originals; narrow dialog remains bounded; native Escape closes and returns focus.');
  await click('worship');await page.waitForFunction(()=>!window.previewShell.getObserver().session.control.operator.worship);
  await startThroughChooser();
  await page.waitForFunction(()=>window.previewShell.getObserver().session.control.pending.length>0);
  await click('emergency');await page.waitForFunction(()=>window.previewShell.getObserver().session.control.operator.status==='saved'&&window.previewShell.getObserver().session.control.operator.emergency,{timeout:40000});
  let op=await page.evaluate(()=>window.previewShell.getObserver().session.control.operator);
  assert.ok(op.saved.id);assert.equal(await page.evaluate(()=>window.previewShell.getObserver().session.control.state),'stopped');
  assert.equal(await page.evaluate(()=>window.previewShell.getObserver().session.control.pending.length),0);
  const emergency=JSON.parse(fs.readFileSync(path.join(profile,'SessionLibrary',op.saved.id+'.json')));
  assert.equal(emergency.reason,'emergency');assert.ok(emergency.speech.secondary.includes('യോഹന്നാൻ'));
  assert.equal(JSON.stringify(emergency).includes('SYNTHETIC-ONLY'),false);
  await click('open');await page.locator('[data-operator="preview"]').first().click();
  await page.waitForFunction(()=>window.previewShell.getObserver().session.control.operator.library.selected?.id===window.previewShell.getObserver().session.control.operator.saved.id);
  await page.locator('[data-operator="resume-listen"]').click();await page.waitForFunction(()=>window.previewShell.getObserver().session.control.state==='running',null,{timeout:60000});
  await page.locator('dialog[open]').waitFor({state:'hidden'});
  checks.push('Emergency blocks delivery, cancels held approval, stops and confirms an AI-free bilingual saved record. Explicit Resume & listen stages the selected revision, waits for readiness and starts once.');
  await page.screenshot({path:path.join(output,'operator-emergency-saved.png')});
  await page.keyboard.press('Escape');
  const environment=await page.evaluate(()=>window.verseviewDesktop.environment());
  const processInfo=await application.evaluate(({app})=>({packaged:app.isPackaged,executable:process.execPath}));
  assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(output,'operator-ui-checks.json'),JSON.stringify({result:'PASS',environment,processInfo,backend:state,checks,errors,microphoneSTT:'UNVERIFIED; synthetic callback replay only',visibleVerseVIEW:'UNVERIFIED; fake controller only',windowsPhysical:'UNVERIFIED'},null,2)+'\n');
  console.log(JSON.stringify({result:'PASS',checks,processInfo},null,2));
  if(process.env.VV_OPERATOR_INSPECT==='1')await page.waitForTimeout(45000);
 }catch(error){if(page)await page.screenshot({path:path.join(output,'operator-failure.png')}).catch(()=>{});throw error;}
 finally{if(application)await application.close();if(qaProfile&&path.basename(qaProfile)===tag&&path.basename(path.dirname(qaProfile))==='QA')fs.rmSync(qaProfile,{recursive:true,force:true});fs.rmSync(tmp,{recursive:true,force:true});}
})().catch(error=>{console.error(error);process.exitCode=1;});
