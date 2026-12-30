/* Reviewed cloud routes and write-only credential boundary. */
(function(root){
  'use strict';
  const groq='groq|qwen/qwen3.8-27b', gemini=['gemini|gemini-3.5-flash-lite','gemini|gemini-3.8-flash'];
  const retired=['cloudflare|@cf/qwen/qwen3-30b-a3b-fp8','cloudflare|@cf/meta/llama-3.1-8b-instruct-fp8-fast'];
  const routes={verse:[groq],watcher:['cloudflare|@cf/ibm-granite/granite-4.0-h-micro',groq,...retired],watcher_malayalam:[groq],outline:gemini,summary:gemini};
  const autoRoles=['verse','onwards','watcher','translation','outline','summary'];
  const autoModels=['local|configured','groq|qwen/qwen3.8-27b','groq|openai/gpt-oss-20b','cloudflare|@cf/ibm-granite/granite-4.0-h-micro','cloudflare|@cf/google/gemma-4-26b-a4b-it','cloudflare|@cf/openai/gpt-oss-20b','gemini|gemini-3.5-flash-lite','gemini|gemini-3.8-flash','openrouter|google/gemma-4-26b-a4b-it:free'];
  const credentials=['groq_api_key','gemini_api_key','cloudflare_api_token','cloudflare_account_id','openrouter_api_key','deepgram_api_key','sarvam_api_key','sarvam_api_key_backup','assemblyai_api_key','gladia_api_key'];
  const ceilings={groq:{rpd:100,tpd:200000},cloudflare:{rpd:2000,tpd:1000000},gemini:{rpd:500,tpd:2000000},openrouter:{rpd:50,tpd:100000}};
  const object=v=>v&&typeof v==='object'&&!Array.isArray(v);
  function syncURL(v){
    if(typeof v!=='string'||v.length>2048||/[\s\x00-\x1f\x7f]/.test(v))return false;
    if(!v)return true;
    try{const u=new URL(v),q=u.searchParams;return u.protocol==='https:'&&u.hostname==='drive.google.com'&&!u.username&&!u.password&&!u.port&&!u.hash&&u.pathname==='/uc'
      &&[...q.keys()].length===2&&q.get('export')==='download'&&/^[A-Za-z0-9_-]{10,200}$/.test(q.get('id')||'');}catch{return false;}
  }
  function validate(v){
    const fail=()=>{throw new Error('Invalid cloud settings');};
    if(!object(v)||!Object.keys(v).length||Object.keys(v).some(k=>!['enabled','routes','auto_roles','auto_routes','auto_permissions','gemini_eligible_roles','watcher_min_gap','limits','confirmed','sync_url','credentials'].includes(k)))fail();
    if('enabled'in v&&typeof v.enabled!=='boolean')fail();
    if('sync_url'in v&&!syncURL(v.sync_url))fail();
    if('watcher_min_gap'in v&&(!Number.isFinite(v.watcher_min_gap)||v.watcher_min_gap<10||v.watcher_min_gap>300))fail();
    if('confirmed'in v&&(!Array.isArray(v.confirmed)||v.confirmed.some(p=>!Object.hasOwn(ceilings,p))))fail();
    if('auto_roles'in v&&(!Array.isArray(v.auto_roles)||v.auto_roles.some(r=>!autoRoles.includes(r))||new Set(v.auto_roles).size!==v.auto_roles.length))fail();
    if('auto_routes'in v&&(!object(v.auto_routes)||Object.keys(v.auto_routes).length!==autoRoles.length||autoRoles.some(r=>!Array.isArray(v.auto_routes[r])||v.auto_routes[r].length>6||new Set(v.auto_routes[r]).size!==v.auto_routes[r].length||v.auto_routes[r].some(m=>!autoModels.includes(m)))))fail();
    if('auto_permissions'in v&&(!Array.isArray(v.auto_permissions)||v.auto_permissions.some(p=>typeof p!=='string'||!autoRoles.includes(p.split('|')[0])||(!Object.hasOwn(ceilings,p.split('|')[1])&&p.split('|')[1]!=='local'))))fail();
    if('gemini_eligible_roles'in v&&(!Array.isArray(v.gemini_eligible_roles)||v.gemini_eligible_roles.some(r=>!autoRoles.includes(r))))fail();
    if(Array.isArray(v.auto_roles)&&object(v.auto_routes)&&Array.isArray(v.auto_permissions)&&Array.isArray(v.gemini_eligible_roles))for(const role of v.auto_roles){
      const pairs=v.auto_routes[role]||[];if(!pairs.length)fail();
      for(const pair of pairs){const provider=pair.split('|')[0];if((provider!=='local'&&(!Array.isArray(v.confirmed)||!v.confirmed.includes(provider)))||!v.auto_permissions.includes(`${role}|${provider}`))fail();if(provider==='gemini'&&!v.gemini_eligible_roles.includes(role))fail();}
    }
    if('routes'in v&&(!object(v.routes)||Object.keys(v.routes).length!==Object.keys(routes).length||Object.entries(routes).some(([k,a])=>!a.includes(v.routes[k]))))fail();
    if('limits'in v&&(!object(v.limits)||Object.keys(v.limits).length!==Object.keys(ceilings).length||Object.entries(ceilings).some(([p,caps])=>!object(v.limits[p])||Object.keys(v.limits[p]).length!==2||Object.entries(caps).some(([k,cap])=>!Number.isSafeInteger(v.limits[p][k])||v.limits[p][k]<1||v.limits[p][k]>cap))))fail();
    if('credentials'in v&&(!object(v.credentials)||Object.entries(v.credentials).some(([k,s])=>!credentials.includes(k)||typeof s!=='string'||!s.length||s.length>512||/[\s\x00-\x1f\x7f]/.test(s)||(k==='cloudflare_account_id'&&!/^[a-fA-F0-9]{32}$/.test(s)))))fail();
    return JSON.parse(JSON.stringify(v));
  }
  function decode(v){
    if(!object(v))return null;
    try{
      const safe=validate({enabled:v.enabled,routes:v.routes,auto_roles:v.auto_roles||[],auto_routes:v.auto_routes||Object.fromEntries(autoRoles.map(r=>[r,[]])),auto_permissions:v.auto_permissions||[],gemini_eligible_roles:v.gemini_eligible_roles||[],watcher_min_gap:v.watcher_min_gap,limits:v.limits,confirmed:v.confirmed,sync_url:v.sync_url});
      safe.credentials=Object.fromEntries(credentials.map(k=>[k,v.credentials?.[k]===true]));return safe;
    }catch{return null;}
  }
  const api={routes,retired,autoRoles,autoModels,credentials,ceilings,syncURL,validate,decode};
  if(typeof module!=='undefined'&&module.exports)module.exports=api;else root.cloudPolicy=api;
})(globalThis);
