(() => {
  'use strict';
  const root=document.getElementById('verseview-prototype');
  const languages={en:'English',ml:'Malayalam',hi:'Hindi',multi:'Multilingual'};
  const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let dialog=null,opener=null,pending=null,notice='',signature='',pinned=false,startBusy=false,startEpoch=0,startIdentity=null;
  const refresh=()=>root.dispatchEvent(new Event('preview:observer'));
  const trace=event=>window.verseviewDesktop?.traceLaunch?.(event)?.catch(()=>{});
  const get=()=>window.previewShell.getObserver();
  const ready=(s,action)=>s.connection==='connected'&&s.session?.control?.actions.includes(action);
  const sameCompanion=(s,identity)=>Boolean(identity?.companionInstance&&s?.companionInstance===identity.companionInstance&&s.session?.pid===identity.pid);
  const verifiedReconnect=(s,identity)=>s?.connection==='reconnecting'&&sameCompanion(s,identity);
  const matchingResult=(control,id,action)=>control?.results?.find(row=>row.id===id&&row.action===action);
  const sameOwnedInstance=(s,identity)=>s?.connection==='connected'&&s.session?.control?.id===identity?.hostId&&(!identity?.companionInstance||(s.companionInstance===identity.companionInstance&&s.session?.pid===identity.pid));
  const awaitingCorrelatedTransition=(s,identity,action)=>sameOwnedInstance(s,identity)&&(
    (action==='new_session'&&identity.newSessionOutcomePending===true)
    ||(action==='start'&&identity.startOutcomePending===true)
  );
  const correlatedSessionTransition=(s,identity,action)=>{
    if(!sameOwnedInstance(s,identity)||s.session?.session_id===identity.sessionId)return false;
    if(action==='new_session'&&identity.allowNewSessionRotation){
      return matchingResult(s.session.control,identity.newSessionCommandId,'new_session')?.outcome==='requested';
    }
    if(action==='start'&&identity.allowStartRotation&&!identity.startSessionRotationUsed){
      return matchingResult(s.session.control,identity.startCommandId,'start')?.outcome==='requested'&&s.session.control.state==='running';
    }
    return false;
  };
  const canStartNew=s=>ready(s,'new_session')||(ready(s,'stop')&&ready(s,'save_session'));
  function sessionRows(rows,disabled){
    if(!rows?.length)return '<p class="vv-caption">No saved sessions yet. You can start a new session above.</p>';
    const groups=new Map();
    for(const row of rows){
      const date=row.saved_at?new Date(row.saved_at):null;
      const key=date&&!Number.isNaN(date.valueOf())?`${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`:'unknown';
      if(!groups.has(key))groups.set(key,{date,rows:[]});groups.get(key).rows.push(row);
    }
    const today=new Date();
    return [...groups.values()].sort((a,b)=>(b.date?.valueOf()||0)-(a.date?.valueOf()||0)).map(group=>{
      const d=group.date,label=!d?'Date unavailable':d.getFullYear()===today.getFullYear()&&d.getMonth()===today.getMonth()&&d.getDate()===today.getDate()?'Today':d.toLocaleDateString(undefined,{weekday:'long',year:'numeric',month:'long',day:'numeric'});
      return `<h3 class="vv-session-date">${escape(label)}</h3>${group.rows.map(r=>`<button class="vv-btn vv-session-row" type="button" data-operator="preview" data-record="${r.id}" data-focus-key="${r.id}" ${disabled||r.kind==='invalid'?'disabled':''}><strong>${escape(r.saved_at?new Date(r.saved_at).toLocaleTimeString():'Unreadable record')}</strong><span>${r.kind==='session'?'Resumable session':r.kind==='transcript'?'Text archive':'Unreadable · retained'} · ${escape(r.reason)}</span></button>`).join('')}`;
    }).join('');
  }
  function render(s){
    const op=s.session?.control?.operator;
    if(!op)return '';
    const count=Number(op.worship_suppressed_count||0);
    const worshipMessage=`Worship is ${op.worship?'on':'off'}; ${count} verse requests have been suppressed this session. ${op.worship?'Speech continues. Press Worship off to resume with fresh speech; suppressed references are not replayed.':'Fresh verse requests can be presented when the normal delivery checks pass.'}`;
    const message=[notice||op.message,worshipMessage].filter(Boolean).join(' ');
    return message?`<p class="vv-caption vv-operator-notice" role="status">${escape(message)}</p>`:'';
  }
  function header(s){
    const op=s.session?.control?.operator;
    return `<button class="vv-btn" type="button" data-operator="worship" aria-pressed="${op?.worship===true}" ${op&&ready(s,'set_worship')&&!pending?'':'disabled'}>Worship ${op?.worship?'on':'off'}</button><button class="vv-btn" type="button" data-operator="pin" aria-pressed="${pinned}">Always on top ${pinned?'on':'off'}</button><button class="vv-btn" type="button" data-operator="save" ${ready(s,'save_session')&&!pending?'':'disabled'}>Save session</button>`;
  }
  function navigation(s,mark=''){
    const op=s.session?.control?.operator,recovery=s.session?.control?.recovery;
    const label=['available','invalid'].includes(recovery?.status)?'Recovery needs a choice':op?.saved?.saved_at?`Saved ${new Date(op.saved.saved_at).toLocaleTimeString()}`:op?'Browse sessions':'Prepare speech setup to browse';
    return `<button type="button" class="vv-sessions-launch" data-operator="open" aria-label="Saved sessions" aria-haspopup="dialog" ${ready(s,'list_sessions')?'':'disabled'}>${mark}<span class="vv-sessions-nav-text">Saved sessions<small>${escape(label)}</small></span></button>`;
  }
  function recoveryNotice(s){
    const recovery=s.session?.control?.recovery;
    if(!['available','invalid'].includes(recovery?.status))return '';
    return `<div class="vv-recovery-prompt" role="status"><span>${recovery.status==='invalid'?'Saved session needs attention.':'Saved session available.'} Choose Resume or Start new before listening.</span><button type="button" class="vv-btn" data-operator="recovery" ${ready(s,'list_sessions')?'':'disabled'}>Choose session</button></div>`;
  }
  function safety(s,showWorship=true){
    const op=s.session?.control?.operator;if(!op)return '';
    return `${op.worship&&showWorship?'<span class="vv-badge">Worship on</span>':''}<button class="vv-btn vv-emergency" type="button" data-operator="emergency" ${ready(s,'emergency_save')?'':'disabled'}>${op.emergency&&op.busy?'Stopping & saving…':'Emergency Stop & Save'}</button>`;
  }
  async function send(action,value={}){
    if(pending&&action!=='emergency_save')return;
    const s=get();if(!ready(s,action)){notice='This action is unavailable. Reconnect or wait for the current operation.';refresh();return;}
    notice='Requesting…';pending={action};refresh();
    try{
      const result=await window.verseviewDesktop.operator(s.session.session_id,action,value);
      pending={...result,hostId:s.session.control.id};
      setTimeout(()=>{if(pending?.id===result.id){notice='No acknowledgement received. Check the session state before trying again.';pending=null;refresh();}},12000);
    }catch(error){notice=error.message;pending=null;}
    refresh();
  }
  function sync(){
    const s=get(),c=s.session?.control,op=c?.operator;
    if(startBusy&&startIdentity&&verifiedReconnect(s,startIdentity))trace('operator_sync_reconnecting');
    if(startBusy&&startIdentity&&!verifiedReconnect(s,startIdentity)){
      const sameOwner=sameOwnedInstance(s,startIdentity);
      const pendingSubmission=sameOwner&&(startIdentity.newSessionSubmissionPending||startIdentity.startSubmissionPending
        ||awaitingCorrelatedTransition(s,startIdentity,'new_session')||awaitingCorrelatedTransition(s,startIdentity,'start'));
      if(correlatedSessionTransition(s,startIdentity,'new_session')){
        trace('operator_sync_correlated_new_session');
        startIdentity.sessionId=s.session.session_id;startIdentity.newSessionCommandId=null;startIdentity.newSessionRotationUsed=true;
      }else if(correlatedSessionTransition(s,startIdentity,'start')){
        trace('operator_sync_correlated_start');
        startIdentity.sessionId=s.session.session_id;startIdentity.startSessionRotationUsed=true;
      }else if(!pendingSubmission&&(s.connection!=='connected'||!sameOwner||s.session?.session_id!==startIdentity.sessionId)){
        trace(s.connection==='reconnecting'?'operator_sync_invalid_reconnect':s.connection!=='connected'?'operator_sync_invalid_connection':!sameOwner?'operator_sync_invalid_owner':'operator_sync_invalid_session');
        startEpoch++;startBusy=false;startIdentity=null;notice='The detector connection or session changed. Check its state before trying again.';
      }else if(pendingSubmission&&s.session?.session_id!==startIdentity.sessionId)trace('operator_sync_pending_transition');
    }
    if(pending?.id){
      const result=c?.results.find(r=>r.id===pending.id);
      if(c?.id!==pending.hostId){notice='Connection changed. Refresh the sessions before acting.';pending=null;}
      else if(result){notice=['failed','rejected'].includes(result.outcome)?result.reason:'';pending=null;}
    }
    if(!dialog?.open)return;
    const key=JSON.stringify([op,c?.recovery,c?.pending,s.connection,c?.state,pending,notice,startBusy,startEpoch]);
    if(key===signature)return;signature=key;
    const library=op?.library,selected=library?.selected;
    const disabled=pending||s.connection!=='connected';
    const active=document.activeElement?.getAttribute('data-focus-key');
    const scroll=dialog.querySelector('.vv-session-reader')?.scrollTop||0;
    dialog.innerHTML=`<div class="vv-panel-head"><h2 id="vv-sessions-title">Saved sessions</h2><button class="vv-btn" type="button" data-operator="close" data-focus-key="close" autofocus>Close</button></div><div class="vv-verse-safety"><button class="vv-btn" type="button" data-live-stop ${ready(s,'stop')?'':'disabled'}>Stop listening</button>${safety(s)}</div>${c?.pending.length?window.observerView.controls(s):''}<p class="vv-caption">Opening or previewing a session never starts listening. Choose an explicit action below.</p><div class="vv-control-actions"><button class="vv-btn vv-btn-primary" type="button" data-operator="new-listen" ${startBusy||!canStartNew(s)?'disabled':''}>New session &amp; listen</button><button class="vv-btn vv-btn-primary" type="button" data-operator="resume-listen" ${startBusy||!selected?.resumable||!ready(s,'resume_saved')?'disabled':''}>Resume &amp; listen</button></div><p class="vv-caption" role="status">${escape(startBusy?'Preparing session and waiting for listening readiness…':notice||op?.message||library?.message||'')}</p>${c?.recovery&&['available','invalid','staged'].includes(c.recovery.status)?window.observerView.recovery(s,Boolean(disabled)):''}<div class="vv-session-browser"><nav aria-label="Saved session list">${sessionRows(library?.rows,disabled)}<div class="vv-control-actions"><button class="vv-btn" type="button" data-operator="list" data-page="${Math.max(0,(library?.page||0)-1)}" ${disabled||!library?.page?'disabled':''}>Previous</button><button class="vv-btn" type="button" data-operator="list" data-page="${(library?.page||0)+1}" ${disabled||!library?.more?'disabled':''}>More sessions</button></div></nav><section class="vv-session-reader" tabindex="0" aria-label="Saved session preview">${selected?`<h3>${selected.kind==='session'?'Session preview':'Text archive'}</h3>${['primary','secondary'].map(role=>`<h4>${escape(role==='primary'?'Primary':'Secondary')} · ${escape(languages[selected.languages[role]]||'Language not stored')} ${selected.sources[role]==='context'?'(engine context)':''}</h4><pre lang="${escape(selected.languages[role]||'und')}">${escape(selected[role]||'No text stored for this stream.')}</pre>`).join('')}<p class="vv-caption">${escape(selected.references.join(' · '))}</p>${selected.outline?`<h4>Saved outline</h4><pre>${escape(selected.outline)}</pre>`:''}<div class="vv-control-actions"><button class="vv-btn" type="button" data-operator="text-page" data-offset="${Math.max(0,selected.offset-4000)}" ${disabled||!selected.offset?'disabled':''}>Earlier text</button><button class="vv-btn" type="button" data-operator="text-page" data-offset="${selected.offset+4000}" ${disabled||!selected.more?'disabled':''}>Later text</button>${selected.resumable?`<button class="vv-btn" type="button" data-operator="resume" ${disabled||!ready(s,'resume_saved')?'disabled':''}>Prepare to resume</button>`:'<span class="vv-caption">Text archives cannot restore engine context.</span>'}</div>${c.state!=='stopped'?'<p class="vv-caption">Stop listening before preparing another session.</p>':''}`:'<p class="vv-caption">Select a dated session to read it.</p>'}</section></div>`;
    dialog.querySelector('.vv-session-reader')?.scrollTo({top:scroll});
    if(active)dialog.querySelector(`[data-focus-key="${active}"]`)?.focus();
  }
  function open(button){
    opener=button;
    if(!dialog){dialog=document.createElement('dialog');dialog.className='vv-session-dialog';dialog.setAttribute('aria-labelledby','vv-sessions-title');root.append(dialog);dialog.addEventListener('close',()=>{if(startBusy){startEpoch++;startBusy=false;startIdentity=null;notice='Start cancelled. Check the session state before trying again.';}signature='';const target=opener?.isConnected&&opener.getClientRects().length?opener:[...root.querySelectorAll('[data-operator="open"]')].find(b=>!b.disabled&&b.getClientRects().length);target?.focus();refresh();});}
    signature='';dialog.showModal();sync();dialog.querySelector('[autofocus]')?.focus();send('list_sessions',{page:0});
  }
  function waitForStarted(epoch){
    return new Promise((resolve,reject)=>{
      const deadline=Date.now()+60000;
      const poll=()=>{
        if(epoch!==startEpoch)return reject(new Error('Start cancelled. Listening status may still be changing; check the detector.'));
        const s=get(),c=s.session?.control;
        if(verifiedReconnect(s,startIdentity)){
          if(Date.now()>=deadline)return reject(new Error('The detector connection did not recover before the Start deadline. Listening status is unknown.'));
          setTimeout(poll,250);return;
        }
        if(s.connection!=='connected'||c?.id!==startIdentity?.hostId)return reject(new Error('Detector connection or host changed. Listening status is unknown.'));
        if(startIdentity.companionInstance&&(s.companionInstance!==startIdentity.companionInstance||s.session?.pid!==startIdentity.pid))return reject(new Error('Verification backend instance changed. Listening status is unknown.'));
        if(s.session?.session_id!==startIdentity.sessionId&&startIdentity.startOutcomePending===true
          &&sameOwnedInstance(s,startIdentity)&&!matchingResult(c,startIdentity.startCommandId,'start')){
          if(Date.now()>=deadline)return reject(new Error('Start session transition was not acknowledged before the deadline. Listening status is unknown.'));
          setTimeout(poll,250);return;
        }
        if(s.session?.session_id!==startIdentity.sessionId){
          if(correlatedSessionTransition(s,startIdentity,'start')){startIdentity.sessionId=s.session.session_id;startIdentity.startSessionRotationUsed=true;}
          else return reject(new Error('Session changed without the submitted Start acknowledgement. Listening status is unknown.'));
        }
        const failure=matchingResult(c,startIdentity.startCommandId,'start');
        if(failure&&['failed','rejected'].includes(failure.outcome))return reject(new Error(failure.reason||'The detector rejected Start.'));
        if(failure&&failure.outcome==='requested'&&c.state==='running'&&s.session?.session_id===startIdentity.sessionId)return resolve(true);
        if(Date.now()>=deadline)return reject(new Error('Listening did not become ready. Check the detector before trying again.'));
        setTimeout(poll,250);
      };
      poll();
    });
  }
  async function startChosen(mode){
    if(startBusy)return;
    const initial=get(),control=initial.session?.control,sessionId=initial.session?.session_id;
    if(initial.connection!=='connected'||!sessionId){notice='Connect to the detector before starting.';refresh();return;}
    if(mode==='resume'&&(!control?.operator?.library?.selected?.resumable||!control.actions.includes('resume_saved'))){notice='Select a resumable saved session first.';refresh();return;}
    if(mode==='new'&&!canStartNew(initial)){notice='The detector is not ready to create a new session.';refresh();return;}
    startBusy=true;const epoch=++startEpoch;startIdentity={sessionId,hostId:control.id,pid:initial.session?.pid,companionInstance:initial.companionInstance||null,allowNewSessionRotation:mode==='new'};trace('operator_start_transaction');notice='';refresh();
    try{
      if(mode==='new'){
        const prepared=await window.observerView.newSession(()=>epoch===startEpoch,
          ()=>{if(epoch===startEpoch){startIdentity.newSessionSubmissionPending=true;trace('operator_new_session_pending');}},
          submitted=>{if(epoch===startEpoch){startIdentity.newSessionSubmissionPending=false;startIdentity.newSessionOutcomePending=true;startIdentity.newSessionCommandId=submitted.id;trace('operator_new_session_submitted');}});
        if(!prepared||typeof prepared!=='object')throw new Error(window.previewShell.getObserver().session?.control?.operator?.message||'The new session could not be prepared.');
        if(prepared.controlId!==startIdentity.hostId)throw new Error('The detector host changed while creating the session. Check its state.');
        if(prepared.sessionId!==startIdentity.sessionId){
          const confirmed=get();
          if(!sameOwnedInstance(confirmed,startIdentity)||confirmed.session?.session_id!==prepared.sessionId||matchingResult(confirmed.session.control,prepared.commandId,'new_session')?.outcome!=='requested')throw new Error('New-session result did not match the confirmed session identity.');
          startIdentity.sessionId=prepared.sessionId;startIdentity.newSessionRotationUsed=true;
        }
        startIdentity.newSessionOutcomePending=false;
        startIdentity.newSessionCommandId=null;startIdentity.allowNewSessionRotation=false;
      }else{
        const current=get(),selected=current.session?.control?.operator?.library?.selected;
        if(current.connection!=='connected'||current.session?.session_id!==sessionId||current.session.control.id!==startIdentity.hostId||!selected?.resumable)throw new Error('The selected session or detector changed. Refresh the session list.');
        const submitted=await window.verseviewDesktop.operator(sessionId,'resume_saved',{record_id:selected.id,record_revision:selected.revision});
        if(epoch!==startEpoch)throw new Error('Start cancelled. The saved session may have been staged; check its status.');
        const staged=await waitForStage(epoch,submitted.id);
        if(!staged)throw new Error('The saved session was not confirmed as staged.');
      }
      if(epoch!==startEpoch)throw new Error('Start cancelled. Listening remains stopped.');
      const current=get(),c=current.session?.control;
      if(current.connection!=='connected'||current.session?.session_id!==startIdentity.sessionId||c?.id!==startIdentity.hostId||c.state!=='stopped'||!c.actions.includes('start'))throw new Error('Session preparation completed, but Start is unavailable. Review the session state.');
      notice='Starting listening…';refresh();
      startIdentity.allowStartRotation=true;
      startIdentity.startSubmissionPending=true;
      const command=await window.verseviewDesktop.startEngine(startIdentity.sessionId);
      if(!command?.id||command.action!=='start'||command.outcome!=='submitted')throw new Error('The Start command was not acknowledged for the prepared session. Check the detector state.');
      startIdentity.startCommandId=command.id;startIdentity.startSubmissionPending=false;
      startIdentity.startOutcomePending=true;
      await waitForStarted(epoch);
      startIdentity.startOutcomePending=false;
      startIdentity.allowStartRotation=false;
      if(dialog?.open)dialog.close();notice='Listening.';
    }catch(error){if(epoch===startEpoch)notice=error.message||'Could not start listening.';}
    finally{if(epoch===startEpoch){startBusy=false;startIdentity=null;}refresh();}
  }
  function waitForStage(epoch,commandId){
    return new Promise((resolve,reject)=>{
      const deadline=Date.now()+60000;
      const poll=()=>{
        if(epoch!==startEpoch)return reject(new Error('Start cancelled. Check the saved session status.'));
        const s=get(),c=s.session?.control;
        if(verifiedReconnect(s,startIdentity)){
          if(Date.now()>=deadline)return reject(new Error('The detector connection did not recover before the session deadline. Check its state.'));
          setTimeout(poll,250);return;
        }
        if(s.connection!=='connected'||s.session?.session_id!==startIdentity?.sessionId||c?.id!==startIdentity?.hostId)return reject(new Error('Detector connection or session changed.'));
        if(startIdentity.companionInstance&&(s.companionInstance!==startIdentity.companionInstance||s.session?.pid!==startIdentity.pid))return reject(new Error('Verification backend instance changed.'));
        const result=c.results?.find(row=>row.id===commandId);
        if(result&&['failed','rejected'].includes(result.outcome))return reject(new Error(result.reason||'Resume was rejected.'));
        if(result&&c.recovery?.status==='staged')return resolve(true);
        if(Date.now()>=deadline)return reject(new Error('Resume was not confirmed. Check the saved session status.'));
        setTimeout(poll,250);
      };
      poll();
    });
  }
  root.addEventListener('preview:observer',sync);
  root.addEventListener('preview:backend',sync);
  root.addEventListener('click',event=>{
    if(startBusy&&(event.target.closest('[data-live-stop]')||event.target.closest('[data-engine-action="panic"]'))){
      startEpoch++;startBusy=false;startIdentity=null;notice='Start cancelled. Checking the safety action…';refresh();
    }
  },true);
  root.addEventListener('click',async event=>{
    const button=event.target.closest('[data-operator]');if(!button||button.disabled)return;
    const action=button.dataset.operator,s=get(),op=s.session?.control?.operator;
    if(action==='open'||action==='recovery'){open(button);return;}
    if(action==='close'){if(startBusy){startEpoch++;startBusy=false;startIdentity=null;notice='Start cancelled. Check the session state before trying again.';}dialog.close();return;}
    if(action==='new-listen'){await startChosen('new');return;}
    if(action==='resume-listen'){await startChosen('resume');return;}
    if(action==='pin'){
      try{pinned=(await window.verseviewDesktop.setAlwaysOnTop(!pinned)).alwaysOnTop;notice='';}catch(error){notice=error.message;}refresh();return;
    }
    if(action==='emergency'){if(startBusy){startEpoch++;startBusy=false;startIdentity=null;}window.consumerFlow?.cancel();send('emergency_save');return;}
    if(action==='worship'){send('set_worship',{enabled:!op.worship});return;}
    if(action==='save'){send('save_session');return;}
    if(action==='list')send('list_sessions',{page:Number(button.dataset.page)});
    if(action==='preview')send('preview_session',{record_id:button.dataset.record,page:0});
    if(action==='text-page'&&op.library.selected)send('preview_session',{record_id:op.library.selected.id,page:Number(button.dataset.offset)});
    if(action==='resume'&&op.library.selected)send('resume_saved',{record_id:op.library.selected.id,record_revision:op.library.selected.revision});
    if(action==='live-stop'&&startBusy){startEpoch++;startBusy=false;startIdentity=null;notice='Start cancelled. Checking Stop…';}
  });
  window.verseviewDesktop?.windowState?.().then(value=>{pinned=value.alwaysOnTop===true;refresh();}).catch(()=>{});
  window.operatorTools=Object.freeze({render,safety,header,navigation,recoveryNotice,openSessions:()=>open(null),verifiedReconnect,correlatedSessionTransition,awaitingCorrelatedTransition});
})();
