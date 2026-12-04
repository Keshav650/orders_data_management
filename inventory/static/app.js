'use strict';
const $=s=>document.querySelector(s),esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let meta,data,backup,candidates={rows:[],errors:[]},page='stock',search='',busy=false,saveAction=null,loading=0,validateEditorSave=null;
const titles={stock:['Your shared warehouse.','Sellable stock is physical stock on hand. Reserved units are included in physical stock. Available = sellable on hand minus reserved.'],products:['Master product catalogue','One master SKU for each physical stock unit. A brush set can itself be one stock unit.'],mappings:['Marketplace mappings','Map each listing to one or more master products. Bundle quantities consume those exact components.'],ledger:['Stock movements','Receipts, dispatches and corrections are recorded as dated documents.']};
async function api(path,value){const options=value===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Inventory-Token':meta.token},body:JSON.stringify(value)};const r=await fetch(path,options);const v=await r.json();if(!r.ok)throw Error(v.error||'Request failed');return v;}
function notice(message,error=false){$('#notice').hidden=false;$('#notice').textContent=message;$('#notice').className=error?'error':'';}
function table(headers,rows){return `<div class="table-wrap"><table><thead><tr>${headers.map(h=>`<th>${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows||`<tr><td colspan="${headers.length}" class="empty">No records yet.</td></tr>`}</tbody></table></div>`;}
function card(label,n,sub){return `<div class="card"><div class="label">${esc(label)}</div><div class="value">${esc(n)}</div><small>${esc(sub)}</small></div>`;}
function matches(...v){return v.join(' ').toLowerCase().includes(search.toLowerCase());}
function wireSearch(){if($('#search'))$('#search').oninput=e=>{search=e.target.value;const pos=e.target.selectionStart;render();$('#search').focus();$('#search').setSelectionRange(pos,pos);};}
function searchBox(label){return `<div class="toolbar"><input id="search" type="search" aria-label="${esc(label)}" placeholder="${esc(label)}" value="${esc(search)}"></div>`;}
async function refresh(){const id=++loading;const [next,b,biz,sync,catalogue]=await Promise.all([api('/api/stock?as_of='+encodeURIComponent($('#asof').value)),api('/api/backup/status'),api('/api/business?as_of='+encodeURIComponent($('#asof').value)),api('/api/stock-sync'),page==='mappings'?api('/api/candidates'):null]);if(id!==loading)return;if(catalogue)candidates=catalogue;data=next;backup=b;business=biz;stockSync=sync;$('#export').href='/api/export?as_of='+encodeURIComponent(data.as_of);render();showBackupAlert();if(typeof showTrackingAlert==='function')showTrackingAlert();}
function showBackupAlert(){const e=$('#backup-alert');e.hidden=!!backup.ok;e.textContent=backup.ok?'':'Backup needs attention: '+(backup.error||'No verified snapshot yet')+'. Saved changes remain recorded. Manage backups in the main workspace at http://127.0.0.1:8790.';}
function render(){
 if(!data)return;$('#title').textContent=titles[page][0];$('#description').textContent=titles[page][1];document.querySelectorAll('[data-page]').forEach(b=>b.classList.toggle('active',b.dataset.page===page));
 if(page==='stock')stockPage();else if(page==='products')productsPage();else if(page==='mappings')mappingsPage();else if(page==='ledger')ledgerPage();else businessPage();wireSearch();if(typeof wireVoids==='function')wireVoids();
}
function stockPage(){
 const t=data.totals,rows=data.products.filter(p=>matches(p.sku,p.name));
 $('#content').innerHTML=`<div class="cards">${card('Master products',t.products,'Physical stock units, not marketplace listings')}${card('Sellable on hand',t.sellable,'Shared across all selling accounts')}${card('Damaged on hand',t.damaged,'Excluded from sellable stock')}${card('At or below reorder level',t.low_stock,'Based on each product’s reorder quantity')}</div>${!t.products?'<div class="hint">Start with your master products, map listings, then record a physical opening stock count. Existing sales history does not establish current stock.</div>':''}<section class="panel">${searchBox('Search SKU or product')}${table(['Master product','Unit','Sellable on hand','Reserved','Available','Awaiting inspection','Damaged','Reorder level','Status'],rows.map(p=>`<tr><td>${esc(p.sku)}<small>${esc(p.name)}</small></td><td>${esc(p.unit)}</td><td>${p.sellable}</td><td>${p.reserved||0}</td><td>${p.available??p.sellable}</td><td>${p.awaiting_inspection||0}</td><td>${p.damaged}</td><td>${p.reorder_level}</td><td>${p.low_stock?'<span class="badge warning">Low stock</span>':'In stock'}</td></tr>`).join(''))}</section>`;
}
function productsPage(){
 const rows=data.products.filter(p=>matches(p.sku,p.name));
 $('#content').innerHTML=`<section class="panel"><div class="section-heading"><h2>Physical products</h2><button id="new-product" class="primary">+ Add product</button></div>${searchBox('Search SKU or product')}${table(['Master SKU','Product','Stock unit','Reorder level',''],rows.map(p=>`<tr><td>${esc(p.sku)}</td><td>${esc(p.name)}<small>${esc(p.notes)}</small></td><td>${esc(p.unit)}</td><td>${p.reorder_level}</td><td><button data-edit-product="${p.id}">Edit</button> <button data-add-stock="${p.id}">Add stock</button></td></tr>`).join(''))}</section>`;
 document.querySelectorAll('[data-add-stock]').forEach(button=>button.onclick=()=>movementEditor(button.dataset.addStock));
 $('#new-product').onclick=()=>productEditor();document.querySelectorAll('[data-edit-product]').forEach(b=>b.onclick=()=>productEditor(data.products.find(p=>p.id===Number(b.dataset.editProduct))));
}
function productOptions(selected){return '<option value="">Choose master product</option>'+data.products.map(p=>`<option value="${p.id}" ${p.id===Number(selected)?'selected':''}>${esc(p.sku)} · ${esc(p.name)}</option>`).join('');}
function productEditor(p={}){
 openEditor(p.id?'Edit product':'Add master product',`<div class="fields"><label>Master SKU<input name="sku" value="${esc(p.sku)}" ${p.id?'readonly':''} required></label><label>Product name<input name="name" value="${esc(p.name)}" required></label><label>Stock unit<input name="unit" value="${esc(p.unit||'piece')}" required placeholder="piece, set, bottle, pair"></label><label>Reorder level<input type="number" name="reorder_level" min="0" step="1" value="${p.reorder_level||0}" required></label></div><label>Notes<textarea name="notes">${esc(p.notes)}</textarea></label><p class="small-note">Use the unit you physically count. A set of 20 brushes can be one “set”; a two-set listing consumes 2 sets.</p>`,async form=>{await save('/api/product',{...Object.fromEntries(new FormData(form)),...(p.id?{id:p.id}:{})});});
}
function componentRow(c={}){return `<div class="component-row">${masterProductPicker(c.product_id,'Master product')}<label>Units per listing<input class="component-units" type="number" min="1" step="1" value="${c.units||1}" required></label><button type="button" data-remove-row>Remove</button></div>`;}
function wireRemove(){document.querySelectorAll('[data-remove-row]').forEach(b=>b.onclick=()=>b.parentElement.remove());}
function skuSuggestions(account,query){
 const mapped=new Set(data.listings.map(l=>l.account_id+'\n'+l.seller_sku)),seen=new Set(),needle=query.trim().toLowerCase();
 return candidates.rows.filter(c=>{const key=c.account_id+'\n'+c.seller_sku;if(c.account_id!==account||mapped.has(key)||seen.has(key))return false;seen.add(key);return `${c.seller_sku} ${c.title}`.toLowerCase().includes(needle);}).slice(0,20);
}
function wireSkuSearch(){
 const form=$('#editor'),input=form.elements.seller_sku,results=$('#sku-results'),wrapper=$('#sku-picker');let autoTitle='';
 const close=()=>{results.hidden=true;input.setAttribute('aria-expanded','false');};
 const show=()=>{
  const rows=skuSuggestions(form.elements.account_id.value,input.value);results.hidden=false;input.setAttribute('aria-expanded','true');
  results.innerHTML=rows.length?rows.map((c,i)=>`<button type="button" role="option" aria-selected="false" data-sku-choice="${i}"><strong>${esc(c.seller_sku)}</strong><small>${esc(c.title||c.marketplace)}</small></button>`).join(''):'<p>No unmapped matches for this account. You can enter a new SKU.</p>';
  const buttons=[...results.querySelectorAll('[data-sku-choice]')];
  buttons.forEach((button,i)=>{
   button.onclick=()=>{const c=rows[i];input.value=c.seller_sku;if(!form.elements.title.value||form.elements.title.value===autoTitle){form.elements.title.value=c.title||'';autoTitle=c.title||'';}input.focus();close();};
   button.onkeydown=e=>{if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();buttons[(i+(e.key==='ArrowDown'?1:buttons.length-1))%buttons.length].focus();}else if(e.key==='Escape'){e.preventDefault();input.focus();close();}};
  });
 };
 input.oninput=show;input.onfocus=show;input.onkeydown=e=>{if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close();}else if(e.key==='ArrowDown'){e.preventDefault();show();results.querySelector('button')?.focus();}else if(e.key==='Enter'&&!results.hidden&&results.querySelector('button')){e.preventDefault();results.querySelector('button').click();}};
 form.elements.account_id.onchange=()=>{if(form.elements.title.value===autoTitle)form.elements.title.value='';autoTitle='';show();};
 wrapper.onfocusout=e=>{if(!wrapper.contains(e.relatedTarget))close();};
}
function listingEditor(l={}){
 if(!data.products.length){notice('Create a master product first.',true);return;}
 openEditor('Map marketplace listing',`<div class="fields"><label>Selling account<select name="account_id" required ${l.id?'disabled':''}>${data.accounts.map(a=>`<option value="${a.id}" ${a.id===(l.account_id||'flipkart-main')?'selected':''}>${esc(a.name)}</option>`).join('')}</select></label><div id="sku-picker" class="sku-picker"><label>Marketplace SKU<input name="seller_sku" value="${esc(l.seller_sku)}" ${l.id?'readonly':''} required autocomplete="off" placeholder="Type SKU or product name" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="sku-results"></label><div id="sku-results" class="sku-results" role="listbox" aria-label="Matching marketplace SKUs" hidden></div></div></div><label>Listing description<input name="title" value="${esc(l.title)}"></label><h3>Stock consumed by ONE listing unit</h3><div id="components">${(l.components||[{}]).map(componentRow).join('')}</div><button id="add-component" type="button">+ Add component</button><p class="small-note">Search matches unmapped SKUs for the selected account, showing up to 20 results. Use 2 units for a two-pack, or add different products for a mixed bundle. Mapping edits affect future dispatches only.</p>`,async form=>{
  const account=l.id?l.account_id:form.elements.account_id.value;
  if(!l.id&&data.listings.some(v=>v.account_id===account&&v.seller_sku===form.elements.seller_sku.value.trim()))throw Error('This SKU is already mapped. Use Edit mapping to change its components.');
  const components=[...form.querySelectorAll('.component-row')].map(row=>({product_id:row.querySelector('.master-product-id').value,units:row.querySelector('.component-units').value}));
  await save('/api/listing',{...Object.fromEntries(new FormData(form)),account_id:l.id?l.account_id:form.elements.account_id.value,components});
 });
 if(!l.id)wireSkuSearch();
 const components=$('#components');
 components.querySelectorAll('.component-row').forEach(wireMasterProduct);
 $('#add-component').onclick=()=>{
  components.insertAdjacentHTML('beforeend',componentRow());
  const row=components.lastElementChild;
  wireMasterProduct(row);wireRemove();row.querySelector('.master-product-search').focus();
 };wireRemove();
}
function mappingsPage(){
 const rows=data.listings.filter(l=>matches(l.seller_sku,l.title,l.account_name));
 const mapped=new Set(data.listings.map(l=>l.account_id+'\n'+l.seller_sku));
 const available=candidates.rows.filter(c=>!mapped.has(c.account_id+'\n'+c.seller_sku)&&matches(c.seller_sku,c.title,c.marketplace,c.account_name||'')).slice(0,150);
 $('#content').innerHTML=`<section class="panel"><div class="section-heading"><h2>Listing components</h2><div class="toolbar"><button id="refresh-listings">Refresh listings</button><button id="new-listing" class="primary">+ Map listing</button></div></div>${searchBox('Search marketplace SKU or product')}${table(['Account / listing','Components per unit','Can fulfil',''],rows.map(l=>`<tr><td>${esc(l.account_name)}<small>${esc(l.seller_sku)}</small></td><td>${l.components.map(c=>`${c.units} × ${esc(c.sku)}`).join('<br>')}</td><td>${l.can_fulfil}</td><td><button data-edit-listing="${l.id}">Edit mapping</button></td></tr>`).join(''))}</section><details class="panel"><summary>Unmapped SKUs from existing panels</summary><p class="small-note">Read-only suggestions. No products, mappings or stock are inferred automatically. Showing up to 150 matching SKUs.</p>${candidates.errors.map(e=>`<p class="error">${esc(e)}</p>`).join('')}${table(['Selling account','Seller SKU','Source label',''],available.map(c=>`<tr><td>${esc(c.marketplace)}<small>${esc(c.account_name||'Main account')}</small></td><td>${esc(c.seller_sku)}</td><td>${esc(c.title)}</td><td><button data-candidate="${candidates.rows.indexOf(c)}">Map</button></td></tr>`).join(''))}</details>`;
 $('#refresh-listings').onclick=()=>refresh().catch(e=>notice(e.message,true));
 $('#new-listing').onclick=()=>listingEditor();document.querySelectorAll('[data-edit-listing]').forEach(b=>b.onclick=()=>listingEditor(data.listings.find(l=>l.id===Number(b.dataset.editListing))));document.querySelectorAll('[data-candidate]').forEach(b=>b.onclick=()=>listingEditor(candidates.rows[Number(b.dataset.candidate)]));
}
const kinds={opening:'Opening stock',receipt:'Stock receipt',dispatch:'Dispatch listing',return:'Return received',damage:'Move sellable to damaged',writeoff:'Write off stock',adjustment:'Stock adjustment'};
let masterPickerId=0;
const masterProductLabel=p=>`${p.sku} · ${p.name}`;
function masterProductMatches(query){
 const term=query.trim().toLowerCase();
 return data.products.filter(p=>masterProductLabel(p).toLowerCase().includes(term));
}
function masterProductPicker(productId,label='Product'){
 const product=data.products.find(p=>p.id===Number(productId));
 const listId='master-products-'+ ++masterPickerId;
 return `<div class="master-product-picker"><label>${esc(label)}<input class="master-product-search" role="combobox" aria-autocomplete="list" aria-controls="${listId}" aria-expanded="false" autocomplete="off" required placeholder="Choose or search product" value="${esc(product?masterProductLabel(product):'')}"></label><input type="hidden" class="master-product-id" value="${product?.id??''}"><div id="${listId}" class="master-product-list" role="listbox" aria-label="Master products" hidden></div></div>`;
}
function stockLine(productId,chooseCondition=false){
 return `<div class="stock-line">${masterProductPicker(productId)}<label>Units<input class="stock-quantity" type="number" step="1" min="1" value="1" required></label><label>Condition<select class="stock-bucket" required><option value="" disabled ${chooseCondition?'selected':''}>Choose stock condition</option><option value="sellable" ${chooseCondition?'':'selected'}>Sellable</option><option value="damaged">Damaged</option></select></label><label>Cost per stock unit (₹)<input class="stock-cost" type="number" min="0" step="0.01" placeholder="Unknown"></label><button type="button" data-remove-row>Remove</button></div>`;
}
function wireMasterProduct(row){
 const input=row.querySelector('.master-product-search'),selected=row.querySelector('.master-product-id'),list=row.querySelector('.master-product-list');
 let options=[],active=-1;
 const close=()=>{
  list.hidden=true;
  input.setAttribute('aria-expanded','false');
  input.removeAttribute('aria-activedescendant');
 };
 const show=query=>{
  options=masterProductMatches(query);active=-1;
  list.innerHTML=options.map((p,i)=>`<div id="${list.id}-${i}" role="option" aria-selected="false" data-index="${i}">${esc(masterProductLabel(p))}</div>`).join('')||'<div class="small-note">No matching products</div>';
  list.hidden=false;
  input.setAttribute('aria-expanded','true');
  input.removeAttribute('aria-activedescendant');
 };
 const choose=product=>{
  selected.value=product.id;
  input.value=masterProductLabel(product);
  input.setCustomValidity('');
  close();
 };
 input.onfocus=()=>{input.select();show(selected.value?'':input.value);};
 input.onclick=()=>{if(list.hidden){input.select();show(selected.value?'':input.value);}};
 input.oninput=()=>{
  selected.value='';
  input.setCustomValidity('Choose a product from the list.');
  show(input.value);
 };
 input.onblur=close;
 list.onmousedown=e=>e.preventDefault();
 list.onclick=e=>{const option=e.target.closest('[data-index]');if(option)choose(options[Number(option.dataset.index)]);};
 input.onkeydown=e=>{
  if(e.key==='Escape'&&!list.hidden){e.preventDefault();e.stopPropagation();close();return;}
  if(e.key==='Enter'&&!list.hidden){
   e.preventDefault();
   const product=options[active]||(options.length===1?options[0]:null);
   if(product)choose(product);
   return;
  }
  if(!['ArrowDown','ArrowUp'].includes(e.key))return;
  e.preventDefault();
  if(list.hidden)show(selected.value?'':input.value);
  if(!options.length)return;
  list.children[active]?.setAttribute('aria-selected','false');
  active=active<0?(e.key==='ArrowDown'?0:options.length-1):(active+(e.key==='ArrowDown'?1:-1)+options.length)%options.length;
  const option=list.children[active];
  option.setAttribute('aria-selected','true');
  input.setAttribute('aria-activedescendant',option.id);
  option.scrollIntoView({block:'nearest'});
 };
}
function movementEditor(productId=null){
 if(!data.products.length){notice('Add master products before recording stock.',true);page='products';render();return;}
 const request=crypto.randomUUID();
 openEditor('Record stock movement',`<div class="fields"><label>Movement<select name="kind">${Object.entries(kinds).map(([v,label])=>`<option value="${v}">${label}</option>`).join('')}</select></label><label>Effective date<input name="occurred_on" type="date" max="${meta.today}" value="${meta.today}" required></label><label><span id="movement-reference-label">Reference (optional)</span><input name="reference" placeholder="Leave blank to generate a reference"></label><label>Notes / reason<input name="notes" placeholder="Required for damage, write-off or adjustment"></label></div><div id="manual-stock"><div id="stock-lines">${stockLine(productId)}</div><button id="add-stock-line" type="button">+ Add product</button></div><div id="dispatch-stock" hidden><div class="fields"><label>Mapped listing<select name="listing_id"><option value="">Choose listing</option>${data.listings.map(l=>`<option value="${l.id}">${esc(l.account_name)} · ${esc(l.seller_sku)} (${l.can_fulfil} on hand)</option>`).join('')}</select></label><label>Listing quantity<input name="quantity" type="number" step="1" min="1" value="1"></label></div><p class="small-note">All bundle components are deducted together. If any product is short, nothing is saved.</p></div><p id="movement-help" class="small-note"></p>`,async form=>{
  const value={...Object.fromEntries(new FormData(form)),request_id:request};
  if(value.kind!=='dispatch'){delete value.listing_id;delete value.quantity;value.items=[...form.querySelectorAll('.stock-line')].map(row=>({product_id:row.querySelector('.master-product-id').value,quantity:row.querySelector('.stock-quantity').value,bucket:row.querySelector('.stock-bucket').value,unit_cost:row.querySelector('.stock-cost').disabled?'':row.querySelector('.stock-cost').value}));}
  await save('/api/movement',value);
 });
 const toggle=(kindChanged=false)=>{const kind=$('#editor').elements.kind.value,dispatch=kind==='dispatch';$('#manual-stock').hidden=dispatch;$('#dispatch-stock').hidden=!dispatch;$('#editor').querySelectorAll('#manual-stock input,#manual-stock select').forEach(e=>e.disabled=dispatch);$('#editor').elements.listing_id.disabled=!dispatch;$('#editor').elements.listing_id.required=dispatch;$('#editor').elements.quantity.disabled=!dispatch;
  const reference=$('#editor').elements.reference;
  reference.required=dispatch;reference.placeholder=dispatch?'Enter order reference':'Leave blank to generate a reference';
  $('#movement-reference-label').textContent=dispatch?'Order reference':'Reference (optional)';
  document.querySelectorAll('.stock-line').forEach(row=>{
   const qty=row.querySelector('.stock-quantity'),cost=row.querySelector('.stock-cost'),bucket=row.querySelector('.stock-bucket');
   if(kind==='adjustment'&&kindChanged)bucket.value='';
   if(kind==='damage'||kind!=='adjustment'&&!bucket.value)bucket.value='sellable';
   bucket.closest('label').hidden=kind==='damage';
   if(kind==='adjustment')qty.removeAttribute('min');else qty.min='1';
   const updateCost=()=>{cost.disabled=!['opening','receipt','return','adjustment'].includes(kind)||Number(qty.value)<=0;cost.closest('label').hidden=cost.disabled;};
   qty.oninput=updateCost;updateCost();
  });$('#editor').elements.notes.required=['damage','writeoff','adjustment'].includes(kind);
  $('#movement-help').textContent={opening:'Use a physical count before any other movement for that product. Opening stock is recorded once.',receipt:'Record goods physically received. For purchased goods, use Purchases → Receive goods to keep the bill and stock linked.',return:'Choose sellable unless the received goods are damaged. Record each physical return once.',damage:'Moves these quantities from sellable to damaged; total physical stock stays unchanged.',writeoff:'Removes quantities from the selected stock condition.',adjustment:'Enter how many units to add (+) or remove (−) from the selected condition. A damaged adjustment only changes damaged stock. To reclassify units already counted as sellable, choose Move sellable to damaged.'}[kind]||'';
  if(kind==='return')$('#movement-help').textContent+=' Leave the cost blank to use the last known weighted-average cost. If no cost is available, Inventory costs will show it as missing.';
  if(['opening','receipt','adjustment'].includes(kind))$('#movement-help').textContent+=' Enter the cost per stock unit for stock you add. A blank cost will appear as missing in Inventory costs.';
 };
 if(productId)$('#editor').elements.kind.value='receipt';
 const movementKind=$('#editor').elements.kind;
 movementKind.onchange=()=>toggle(true);
 $('#add-stock-line').onclick=()=>{
  const lines=$('#stock-lines');
  lines.insertAdjacentHTML('beforeend',stockLine(null,movementKind.value==='adjustment'));
  wireRemove();toggle();
  wireMasterProduct(lines.lastElementChild);
  lines.lastElementChild.querySelector('.master-product-search').focus();
 };wireMasterProduct($('#stock-lines').firstElementChild);wireRemove();toggle();
}
function ledgerPage(){
 const rows=data.documents.filter(d=>matches(d.reference,d.notes,d.kind,...d.lines.map(l=>l.sku)));
 $('#content').innerHTML=`<section class="panel">${searchBox('Search reference, product or reason')}${table(['Date / movement','Reference','Stock changes','Reason',''],rows.map(d=>`<tr><td>${esc(d.occurred_on)}<small>${esc(({market_dispatch:'Marketplace dispatch',dispatch_reserved:'Order dispatch',supplier_return:'Supplier return',receive:'Purchase receipt',return_inspect:'Return inspection',void:'Correction reversal'})[d.business_kind]||kinds[d.kind]||d.kind)}</small></td><td>${esc(d.reference)}<small>${esc(d.scope)}</small></td><td>${d.lines.map(l=>`${l.quantity>0?'+':''}${l.quantity} ${esc(l.sku)} · ${esc(l.bucket)}`).join('<br>')}</td><td>${esc(d.notes)}</td><td>${d.reversed_by?'Reversed':d.kind==='reversal'?'Reversal':`<button data-reverse="${d.id}">Reverse</button>`}</td></tr>`).join(''))}<p class="small-note">Most recent 300 documents through the selected date. Reversals append an opposite movement; records are never erased. Corrections cannot create negative historical stock.</p></section>`;
 document.querySelectorAll('[data-reverse]').forEach(b=>b.onclick=()=>{const request=crypto.randomUUID(),d=data.documents.find(d=>d.id===b.dataset.reverse);openEditor('Reverse stock document',`<p>Reverse ${esc(d.reference)}. Its stock movements will be offset, and the original remains in history.</p><div class="fields"><label>Effective date<input name="occurred_on" type="date" value="${meta.today}" min="${d.occurred_on}" max="${meta.today}" required></label><label>Reason<input name="notes" required></label></div>`,async form=>{await save('/api/movement',{...Object.fromEntries(new FormData(form)),request_id:request,kind:'reversal',reversal_of:d.id});});});
}
function openEditor(title,fields,action){validateEditorSave=null;$('#dialog-title').textContent=title;$('#editor-fields').innerHTML=fields;$('#form-error').hidden=true;$('#save').hidden=false;$('#save').disabled=false;$('#save').textContent='Save';saveAction=action;if(!$('#dialog').open)$('#dialog').showModal();}
async function save(path,value){const result=await api(path,value);$('#dialog').close();const message=result.backup?.ok===false?'Saved, but backup failed: '+result.backup.error:'Saved. Records and balances have been refreshed.'+(result.stock?.state==='partial'?' Some stock tasks still need a mapping or exception review.':result.stock?.state==='pending'?' Stock update queued for retry.':'');notice(message+(result.reference?' Reference: '+result.reference:''),result.backup?.ok===false);await refresh();}
$('#editor').onsubmit=async e=>{e.preventDefault();if(busy)return;busy=true;$('#save').disabled=true;$('#form-error').hidden=true;$('#editor-fields').inert=true;try{await saveAction(e.target);}catch(err){$('#form-error').textContent=err.message;$('#form-error').hidden=false;}finally{busy=false;$('#save').disabled=false;$('#editor-fields').inert=false;if(validateEditorSave)validateEditorSave();}};
$('#close-dialog').onclick=()=>{if(!busy)$('#dialog').close();};$('#dialog').addEventListener('cancel',e=>{if(busy)e.preventDefault();});
document.querySelectorAll('[data-page]').forEach(b=>b.onclick=()=>{page=b.dataset.page;search='';render();if(page==='mappings'&&meta)refresh().catch(e=>notice(e.message,true));});$('#record-stock').onclick=()=>movementEditor();$('#apply').onclick=()=>refresh().catch(e=>notice(e.message,true));
async function initialize(){try{meta=await api('/api/meta');$('#asof').value=meta.today;await refresh();window.addEventListener('focus',()=>refresh().catch(e=>notice(e.message,true)));document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible')refresh().catch(e=>notice(e.message,true));});}catch(e){notice('Could not load Stock & Accounts: '+e.message,true);}}
initialize();
