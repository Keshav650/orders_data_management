'use strict';
const $=s=>document.querySelector(s),esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let token='',polling=false,changing=false;
let backingUp=false;
const labels={running:'Running',starting:'Starting',stopped:'Not running',error:'Needs attention',conflict:'Port in use'};
function notice(message,error=false){$('#notice').textContent=message;$('#notice').className=error?'error':'';$('#notice').hidden=false;}
async function api(path,body){const r=await fetch(path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Workspace-Token':token},body:JSON.stringify(body)});const value=await r.json();if(!r.ok)throw Error(value.error||'Request failed');return value;}
function cards(state){
 const count=state.services.filter(s=>s.state==='running').length;$('#summary').textContent=`${count} of ${state.services.length} apps running${state.starting?' · Starting apps…':''}`;
 $('#data-path').textContent=state.data_root;$('#backup-path').textContent=state.backup_root;
 $('#start-all').disabled=changing||state.starting||state.stopping;$('#stop-apps').disabled=changing||state.starting||state.stopping||!count;
 $('#apps').innerHTML=state.services.map(s=>`<article class="app-card ${esc(s.id)}"><div class="card-top"><div class="mark" aria-hidden="true">${esc(s.letter)}</div><span class="status ${esc(s.state)}">${esc(labels[s.state]||s.state)}</span></div><h2>${esc(s.name)}</h2><p>${esc(s.description)}</p><p class="message">${esc(s.message)}${s.accounts!=null&&s.state==='running'?` · ${s.accounts} selling account${s.accounts===1?'':'s'}`:''}</p><div class="card-bottom"><span class="port">Local port ${s.port}</span><div class="card-actions">${['stopped','error'].includes(s.state)?`<button data-start="${esc(s.id)}">Start</button>`:''}<a class="open" href="${esc(s.url)}" target="_blank" rel="noopener" ${s.state!=='running'?'aria-disabled="true" tabindex="-1"':''}>Open ${esc(s.name)}</a></div></div></article>`).join('');
 document.querySelectorAll('[data-start]').forEach(b=>b.onclick=()=>start(b.dataset.start));
 document.querySelectorAll('.app-card').forEach(card=>{const service=state.services.find(s=>card.classList.contains(s.id));if(service?.state==='running'){const button=document.createElement('button');button.textContent='Stop';button.dataset.stop=service.id;button.disabled=changing||state.starting||state.stopping;button.onclick=()=>stop(service.id);card.querySelector('.card-actions').prepend(button);}});
}
async function refresh(){if(polling)return;polling=true;try{cards(await api('/api/status'));}catch(e){notice('Could not check app status: '+e.message,true);}finally{polling=false;}}
async function start(service){if(changing)return;changing=true;$('#start-all').disabled=true;try{await api('/api/start',service?{service}:{});notice('Starting the local apps. Already-running apps will be reused.');}catch(e){notice(e.message,true);}finally{changing=false;await refresh();}}
async function stop(service){if(changing)return;changing=true;try{const result=await api('/api/stop-apps',{service});const errors=Object.values(result.errors);notice(errors.length?errors.join('; '):'The selected app has been asked to stop.',errors.length>0);}catch(e){notice(e.message,true);}finally{changing=false;await refresh();}}
$('#start-all').onclick=()=>start();$('#refresh').onclick=refresh;$('#stop-apps').onclick=async()=>{if(changing)return;changing=true;$('#stop-apps').disabled=true;try{const result=await api('/api/stop-apps',{});notice(Object.keys(result.errors).length?'Some apps could not be stopped: '+Object.values(result.errors).join('; '):'Local apps have been asked to stop. Saved data and Meesho team access are unchanged.',Object.keys(result.errors).length>0);}catch(e){notice(e.message,true);}finally{changing=false;await refresh();}};
function backupView(value){
 const latest=value.latest;$('#backup-status').textContent=latest?`Latest full backup: ${latest.saved_at} · ${latest.databases} databases. Verified when created.`:'No full workspace backup yet.';
 $('#download-backup').hidden=!latest;
 const stock=value.stock;$('#stock-backup-status').textContent=stock.ok?`Latest snapshot: ${stock.saved_at}`:'Snapshot needs attention: '+(stock.error||'No snapshot yet');$('#download-stock').hidden=!stock.file;
}
async function refreshBackups(){try{backupView(await api('/api/backup/status'));}catch(e){$('#backup-status').textContent='Could not check backups: '+e.message;}}
async function createBackup(stock=false){
 if(backingUp)return;backingUp=true;$('#backup-all').disabled=true;$('#backup-stock').disabled=true;
 try{const result=await api(stock?'/api/backup/stock':'/api/backup/all',{});if(result.ok===false)throw Error(result.error||'Backup failed');notice(stock?'Stock & Accounts snapshot saved and verified. Cloud upload remains unverified.':`Full backup of ${result.databases} databases saved and verified. Cloud upload remains unverified.`);await refreshBackups();}catch(e){notice('Backup failed: '+e.message,true);}finally{backingUp=false;$('#backup-all').disabled=false;$('#backup-stock').disabled=false;}
}
$('#backup-all').onclick=()=>createBackup();$('#backup-stock').onclick=()=>createBackup(true);
async function initialize(){try{token=(await api('/api/meta')).token;await Promise.all([refresh(),refreshBackups()]);setInterval(refresh,5000);}catch(e){notice('Could not load the workspace: '+e.message,true);}}
initialize();
