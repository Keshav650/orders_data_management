/* Shared account chooser. Every request captures an explicit account ID. */
(()=>{
 'use strict';
 const platform=document.documentElement.dataset.marketplace,storage='selling-account-'+platform;
 const nativeFetch=window.fetch.bind(window);let selected='',accounts=[];
 const escape=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const raw=async(path,body)=>{const r=await nativeFetch(path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const v=await r.json();if(!r.ok)throw Error(v.error||'Account request failed');return v;};
 const ready=(async()=>{
  accounts=await raw('/api/accounts');const saved=localStorage.getItem(storage);
  selected=accounts.some(a=>a.id===saved)?saved:platform+'-main';localStorage.setItem(storage,selected);
  const bar=document.createElement('section');bar.className='selling-account-bar';
  bar.innerHTML=`<label>Selling account<select id="selling-account">${accounts.map(a=>`<option value="${escape(a.id)}" ${a.id===selected?'selected':''}>${escape(a.name)}</option>`).join('')}</select></label><details><summary>Manage accounts</summary><button id="add-selling-account" type="button">+ Add account</button><button id="rename-selling-account" type="button">Rename selected</button><a href="/api/accounts/backup">Download all accounts backup</a><small>Save edits before switching accounts. Each account has separate imports, costs and balances.</small></details>`;
  const sidebar=document.querySelector('aside');sidebar.insertBefore(bar,sidebar.querySelector('.nav-label')||sidebar.querySelector('nav'));
  const dialog=document.createElement('dialog');dialog.id='selling-account-dialog';dialog.innerHTML='<form><h2 id="account-dialog-title"></h2><label>Account / business name<input name="name" maxlength="80" required></label><p class="account-error" role="alert" hidden></p><div><button type="button" id="cancel-account">Cancel</button><button type="submit">Save account</button></div></form>';document.body.append(dialog);
  const edit=mode=>{const form=dialog.querySelector('form');dialog.querySelector('h2').textContent=mode==='create'?'Add selling account':'Rename selling account';form.elements.name.value=mode==='rename'?accounts.find(a=>a.id===selected).name:'';dialog.querySelector('.account-error').hidden=true;
   form.onsubmit=async e=>{e.preventDefault();const button=form.querySelector('button[type="submit"]');button.disabled=true;try{const value=await raw(mode==='create'?'/api/accounts/create':'/api/accounts/rename',{id:selected,name:form.elements.name.value});localStorage.setItem(storage,value.id);location.reload();}catch(err){const error=dialog.querySelector('.account-error');error.textContent=err.message;error.hidden=false;button.disabled=false;}};dialog.showModal();};
  document.querySelector('#selling-account').onchange=e=>{localStorage.setItem(storage,e.target.value);location.reload();};
  document.querySelector('#add-selling-account').onclick=()=>edit('create');document.querySelector('#rename-selling-account').onclick=()=>edit('rename');document.querySelector('#cancel-account').onclick=()=>dialog.close();
  const badge=document.createElement('div');badge.className='selected-account-note';badge.textContent='Account: '+accounts.find(a=>a.id===selected).name+' · Imports and changes apply only to this account.';const heading=document.querySelector('.page-heading');heading?.after(badge);
  const updateLinks=()=>document.querySelectorAll('a[href]').forEach(a=>{const url=new URL(a.href,location.href);if(url.origin===location.origin&&url.pathname.startsWith('/api/')&&url.searchParams.get('account')!==selected){url.searchParams.set('account',selected);a.href=url.href;}});
  updateLinks();new MutationObserver(updateLinks).observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['href']});
 })();
 window.fetch=async(input,options={})=>{
  const url=new URL(typeof input==='string'?input:input.url,location.href);
  if(url.origin!==location.origin||!url.pathname.startsWith('/api/')||url.pathname.startsWith('/api/accounts'))return nativeFetch(input,options);
  await ready;const account=selected;const headers=new Headers(options.headers||{});headers.set('X-Selling-Account',account);
  return nativeFetch(input,{...options,headers});
 };
 document.addEventListener('click',e=>{const a=e.target.closest('a[href]');if(!a)return;const url=new URL(a.href,location.href);if(url.origin===location.origin&&url.pathname.startsWith('/api/')){if(!selected){e.preventDefault();return;}url.searchParams.set('account',selected);a.href=url.href;}},true);
 ready.catch(err=>{const e=document.createElement('p');e.className='account-error';e.setAttribute('role','alert');e.textContent='Could not load selling accounts: '+err.message;document.querySelector('main').prepend(e);});
})();
