(function(root){
 'use strict';
 const defaults={gladia_region:'eu1',gladia_region_confirmed:false,atem_enabled:false,atem_ip:'',atem_key_duration:5,local_whisper_endpoint:'',local_llm_enabled:false,local_llm_endpoint:'',local_llm_model:'',local_llm_timeout:45,local_llm_on_failure:'fallback',local_llm_role_verse:'cloud',local_llm_role_outline:'cloud',local_llm_role_summary:'cloud',local_llm_model_verse:'',local_llm_model_outline:'',local_llm_model_summary:'',local_llm_keep_alive_verse:'30m',local_llm_keep_alive_outline:'15m',local_llm_keep_alive_summary:'10m',local_llm_warm_at_start:false,onwards_mode:'auto',onwards_provider:'inherit',onwards_model:'',onwards_endpoint:'',onwards_transcript_preference:'english_preferred',onwards_interval:3,onwards_timeout:60,onwards_max_advances:40,onwards_requests_per_minute:10,onwards_max_requests:180,onwards_instructions:'',onwards_freepi_terms_reviewed:false,onwards_freepi_external_consent:false,onwards_freepi_use_basis:'unset',onwards_freepi_authorization_ref:'',outline_provider:'inherit',summary_provider:'inherit',freepi_watcher_data_ack:false,freepi_outline_data_ack:false,freepi_summary_data_ack:false,live_points_llm_enabled:false,live_points_prompt:'',llm_enabled:true,rate:16000,chunk:4096,cooldown:3,dedup_window:60,silence_timeout:60,aai_turn_cutoff:5,gcp_interim_flush:4,vv_guild_id:'',discord_log_include_transcripts:false};
 defaults.azure_speech_region='';
 defaults.ai4bharat_model_path='';
 const bounds={atem_key_duration:[.1,120],local_llm_timeout:[5,180],chunk:[128,65536],cooldown:[.1,120],dedup_window:[1,3600],silence_timeout:[1,3600],aai_turn_cutoff:[1,60],gcp_interim_flush:[1,60],onwards_interval:[1,60],onwards_timeout:[10,90],onwards_max_advances:[1,200],onwards_requests_per_minute:[1,60],onwards_max_requests:[1,1000]};
 const integerBounds=['chunk','aai_turn_cutoff','gcp_interim_flush','onwards_timeout','onwards_max_advances','onwards_requests_per_minute','onwards_max_requests'];
 const secrets=['local_llm_auth_token','local_llm_extra_headers','mistral_api_key','cerebras_api_key','azure_speech_key','onwards_deepseek_api_key','onwards_freepi_api_key','onwards_custom_api_key','discord_webhook_url','discord_log_webhook_url','discord_notes_webhook_url','discord_bot_token'];
 function endpoint(v){if(typeof v!=='string'||v.length>512||/[\s\x00-\x1f\x7f]/.test(v))return false;if(!v)return true;try{const u=new URL(v);return ['http:','https:'].includes(u.protocol)&&!!u.hostname&&!u.username&&!u.password&&!u.search&&!u.hash;}catch{return false;}}
 function valid(k,v){
  if(k==='gladia_region')return ['eu1','us1'].includes(v);
  if(k==='gladia_region_confirmed')return typeof v==='boolean';
  if(k==='azure_speech_region')return typeof v==='string'&&v.length<=64&&(!v||/^[a-z0-9-]+$/.test(v));
  if(k==='ai4bharat_model_path')return typeof v==='string'&&v.length<=1024&&!v.includes('\0');
  if(k==='onwards_mode')return ['auto','explicit','off','suggest'].includes(v);
 if(k==='onwards_provider')return ['inherit','auto','groq','cerebras','mistral','local','deepseek','freepi','custom'].includes(v);
  if(['outline_provider','summary_provider'].includes(k))return ['inherit','freepi'].includes(v);
  if(['freepi_watcher_data_ack','freepi_outline_data_ack','freepi_summary_data_ack'].includes(k))return typeof v==='boolean';
  if(k==='onwards_transcript_preference')return ['english_preferred','primary_only','either'].includes(v);
  if(['onwards_freepi_terms_reviewed','onwards_freepi_external_consent'].includes(k))return typeof v==='boolean';
  if(k==='onwards_freepi_use_basis')return ['unset','personal','written_authorization'].includes(v);
  if(k==='onwards_freepi_authorization_ref')return typeof v==='string'&&v.length<=240&&!/[\x00-\x1f\x7f]/.test(v);
  if(k==='onwards_endpoint'){if(typeof v!=='string'||v.length>512||/[\s\x00-\x1f\x7f]/.test(v))return false;if(!v)return true;try{const u=new URL(v),loop=['localhost','127.0.0.1','[::1]'].includes(u.hostname);return !u.username&&!u.password&&!u.search&&!u.hash&&((u.protocol==='https:')||(u.protocol==='http:'&&loop));}catch{return false;}}
  if(k==='onwards_model')return typeof v==='string'&&v.length<=160&&!/[\s\x00-\x1f\x7f]/.test(v);
  if(k==='onwards_instructions')return typeof v==='string'&&v.length<=2000&&!v.includes('\0');
  if(['atem_enabled','local_llm_enabled','local_llm_warm_at_start','live_points_llm_enabled','llm_enabled','discord_log_include_transcripts'].includes(k))return typeof v==='boolean';
  if(k in bounds)return typeof v==='number'&&Number.isFinite(v)&&v>=bounds[k][0]&&v<=bounds[k][1]&&(!integerBounds.includes(k)||Number.isInteger(v));
  if(k==='rate')return [8000,16000,22050,24000,32000,44100,48000].includes(v);
  if(k==='atem_ip')return typeof v==='string'&&(!v||/^\d{1,3}(\.\d{1,3}){3}$/.test(v)&&v.split('.').every(n=>String(Number(n))===n&&Number(n)<=255));
  if(['local_llm_endpoint','local_whisper_endpoint'].includes(k))return endpoint(v);
  if(k==='local_llm_on_failure')return ['fallback','skip'].includes(v);
  if(k.startsWith('local_llm_role_'))return ['cloud','local'].includes(v);
  if(k.startsWith('local_llm_keep_alive_'))return typeof v==='string'&&/^(0|[1-9][0-9]{0,3})(s|m|h)?$/.test(v);
  if(k==='live_points_prompt')return typeof v==='string'&&v.length<=8000&&!v.includes('\0');
  if(k==='vv_guild_id')return typeof v==='string'&&(!v||/^[0-9]{5,24}$/.test(v));
  if(k.startsWith('local_llm_model'))return typeof v==='string'&&v.length<=160&&!/[\s\x00-\x1f\x7f]/.test(v);
  return false;
 }
 function validateSecrets(v){if(!v||typeof v!=='object'||Array.isArray(v)||Object.entries(v).some(([k,s])=>!secrets.includes(k)||typeof s!=='string'||s.length>(k==='local_llm_extra_headers'?8192:2048)||s.includes('\0')))throw new Error('Invalid connection credentials');for(const [k,s]of Object.entries(v)){if(k==='local_llm_extra_headers'){let h;try{h=s?JSON.parse(s):{};}catch{throw new Error('Headers must be a JSON object');}if(!h||Array.isArray(h)||typeof h!=='object'||Object.keys(h).length>16||Object.entries(h).some(([a,b])=>!/^[A-Za-z0-9-]{1,80}$/.test(a)||typeof b!=='string'||/[\r\n\0]/.test(b)))throw new Error('Invalid headers');}else if(k.endsWith('_url')){if(s&&(!endpoint(s)||!s.startsWith('https://')))throw new Error('Use an HTTPS webhook');}else if(/[\s\x00-\x1f\x7f]/.test(s))throw new Error('Credential contains whitespace');}return {...v};}
 const api={defaults,bounds,secrets,valid,endpoint,validateSecrets};if(typeof module!=='undefined'&&module.exports)module.exports=api;else root.optionsPolicy=api;
})(globalThis);
