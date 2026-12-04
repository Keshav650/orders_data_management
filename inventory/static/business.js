'use strict';
let stockSync={enabled:false,start_on:'',last_run:null};
let business={returns:[],bills:[],suppliers:[],cash_accounts:[],expenses:[],events:[],reservations:[],totals:{}};
Object.assign(titles,{
 purchases:['Purchases & suppliers','Upload purchase bills and record received stock.'],
 orders:['Order reservations','Imported marketplace reports update mapped stock automatically. Only exceptions need attention.'],
 returns:['Returns','Track marketplace deliveries and inspect the returned components.'],
 finance:['Payments & expenses','Bills, payments and expenses are separate records linked to your cash and bank accounts.'],
 costs:['Inventory costs','Weighted-average unit cost and stock value through the selected date.'],
 reports:['Business reports','Supplier balances, cash movement and expenses through the selected date.']
});
const rupees=n=>new Intl.NumberFormat('en-IN',{style:'currency',currency:'INR'}).format((n||0)/100);
const masterName=id=>{const p=data.products.find(p=>p.id===Number(id));return p?`${p.sku} · ${p.name}`:'Unknown product';};
function options(rows,label='name',blank='Choose',selected=''){return `<option value="">${esc(blank)}</option>`+rows.map(r=>`<option value="${esc(r.id)}" ${r.id===selected?'selected':''}>${esc(r[label])}</option>`).join('');}
function dateRef(referenceLabel){
 const reference=referenceLabel===null?'':`<label id="reference-label"><span>${referenceLabel||'Reference (optional)'}</span><input name="reference" maxlength="500" ${referenceLabel?'required':'placeholder="Leave blank to generate a reference"'}></label>`;
 return `<div class="fields"><label>Effective date<input name="occurred_on" type="date" max="${meta.today}" value="${meta.today}" required></label>${reference}</div>`;
}
function bizEditor(title,action,fields,extra={},after){
 const request=crypto.randomUUID();
 const isEdit=['edit_supplier','edit_bill','update_stock_cost','link_expense_supplier'].includes(action);
 let referenceLabel='';
 if(action==='draft')referenceLabel=extra.without_invoice?null:'Invoice number';
 if(action==='reserve')referenceLabel='Order reference';
 if(action==='settlement')referenceLabel='Payout reference';
 if(action==='opening_supplier_balance'||action==='allocate_advance'&&extra.oldest_first)referenceLabel=null;
 openEditor(title,(isEdit?'':dateRef(referenceLabel))+fields,async form=>{let v={...Object.fromEntries(new FormData(form)),...extra,action,request_id:request};if(after)v=await after(form,v);await save('/api/business',v);});
}
function businessPage(){if(page==='purchases')purchasesPage();else if(page==='orders')ordersPage();else if(page==='returns')returnsPage();else if(page==='finance')financePage();else if(page==='costs')costsPage();else reportsPage();}
function trackingPanel(){
 const s=stockSync,last=s.last_run,issues=last?.exceptions||[],errors=last?.source_errors||[];
 return `<section class="panel"><div class="section-heading"><h2>Automatic marketplace stock · ${s.enabled||s.active_cutover?'On':'Paused'}</h2><button id="tracking-settings">Stock tracking settings</button></div><p>${s.enabled?`Tracking order dates from ${esc(s.start_on)}. Updates stock when a marketplace import is saved, including when the Stock &amp; Accounts web server is stopped.`:'Enable once to update stock from imported marketplace reports without selecting each order.'}</p><p class="small-note">Pending → reserved; shipped/delivered → physical deduction; cancelled before dispatch → reservation released. Missing dispatch dates use the day the status is observed, labelled in history. Return/lost statuses alone never add or deduct stock.</p>${last?`<p>Last stock processing: ${esc(last.checked_at)} · ${last.changed||0} updated · ${last.unmapped||0} unmapped orders skipped</p>`:''}${last?.error?`<p class="error">${esc(last.error)}</p>`:''}${errors.map(e=>`<p class="error">${esc(e)}</p>`).join('')}${issues.length?`<h3>${issues.length} stock exceptions need attention</h3>${table(['Order / account','SKU','Reason'],issues.map(e=>`<tr><td>${esc(e.key)}<small>${esc(e.account)}</small></td><td>${esc(e.sku)}</td><td>${esc(e.reason)}</td></tr>`).join(''))}`:''}<p class="small-note">Reports must first be imported into the marketplace panels. Saved mapping and stock changes retry queued orders after the tracking start date. Physical returns still require receipt and inspection.</p></section>`;
}
function cutoverPanel(){
 const on=stockSync.cutover_on;
 return `<section class="panel"><div class="section-heading"><h2>Marketplace inventory cutover</h2><div class="toolbar">
 <button id="cutover-settings" ${stockSync.active_cutover?'disabled':''}>Set cutover date</button>
 <button id="cutover-review" ${stockSync.active_cutover?'':'disabled'}>Review cutover orders</button></div></div>
 <p>${on?(stockSync.active_cutover?'Active from ':'Scheduled for ')+esc(on):'No cutover scheduled. Marketplace apps use their existing product costs.'}</p>
 <p class="small-note">Applies to Amazon, Flipkart and Meesho. Dispatches from the cutover date use saved inventory cost and update mapped warehouse stock.</p></section>`;
}
function cutoverEditor(){
 openEditor('Marketplace inventory cutover',`<label>Cutover date<input name="cutover_on" type="date" min="${esc(meta.today)}" value="${esc(stockSync.cutover_on||'')}"></label><p class="small-note">Choose the date your opening count applies. Leave it blank to clear a scheduled cutover. The new rules start on the first eligible import on or after the selected date.</p>`,
  async form=>save('/api/stock-sync/cutover',Object.fromEntries(new FormData(form))));
}
async function cutoverReviewEditor(){
 const queue=await api('/api/stock-sync/cutover');
 const rows=queue.rows.map(r=>`<tr><td><input type="checkbox" name="cutover_item" value="${esc(r.key)}" aria-label="Select order ${esc(r.order_id)}"></td><td>${esc(r.platform)} · ${esc(r.account_name)}<small>${esc(r.order_id)}</small></td><td>${esc(r.sku)}</td><td>${esc(r.ordered)}</td><td>${r.quantity}</td></tr>`).join('');
 openEditor('Review cutover orders',`<p>These orders were placed before cutover and appeared as shipped afterward without an actual dispatch date.</p>${queue.errors.map(error=>`<p class="error">${esc(error)}</p>`).join('')}
 ${rows?table(['Select','Order / account','SKU','Order date','Units'],rows):'<p>No orders are pending cutover review.</p>'}
 ${rows?`<label><input id="cutover-select-all" type="checkbox"> Select all displayed orders</label>
 <div class="fields"><label>For selected orders<select name="decision" required><option value="">Choose a decision</option><option value="opening">Already reflected in opening stock</option><option value="dispatch">Deduct stock and use inventory cost</option></select></label><label>Dispatch date<input name="dispatch_on" type="date" min="${esc(queue.cutover_on)}" max="${esc(meta.today)}" disabled></label></div>`:''}`,
 async form=>{const fields=new FormData(form);await save('/api/stock-sync/cutover/review',{items:fields.getAll('cutover_item'),decision:fields.get('decision'),dispatch_on:fields.get('dispatch_on')});});
 if(!rows){$('#save').hidden=true;return;}
 const form=$('#editor');
 $('#cutover-select-all').onchange=e=>form.querySelectorAll('[name=cutover_item]').forEach(input=>input.checked=e.target.checked);
 form.elements.decision.onchange=e=>{const dispatch=e.target.value==='dispatch';form.elements.dispatch_on.disabled=!dispatch;form.elements.dispatch_on.required=dispatch;};
}
function trackingEditor(){
 openEditor('Automatic stock tracking',`<label><input id="tracking-enabled" type="checkbox" ${stockSync.enabled?'checked':''}> Automatically update mapped stock from marketplace reports</label><label>Order start date<input id="tracking-start" type="date" max="${meta.today}" value="${stockSync.start_on||meta.today}" required></label><p class="small-note">Orders before this date are excluded. Start with orders not already included in your physical opening count or manual movements. Normal orders need no review. Shortages, changed quantities and ambiguous shipping statuses appear as exceptions.</p>`,async()=>{await save('/api/stock-sync/settings',{enabled:$('#tracking-enabled').checked,start_on:$('#tracking-start').value});});
}
function showTrackingAlert(){
 const e=$('#stock-sync-alert'),s=stockSync,last=s.last_run,count=(last?.exceptions?.length||0)+(last?.source_errors?.length||0)+(last?.error?1:0);
 e.hidden=false;e.className=count?'error hint':'hint';
 e.textContent=s.active_cutover?'Marketplace inventory cutover active from '+s.active_cutover+'.':s.enabled?`Automatic stock tracking is on from ${s.start_on}. ${count?count+' exceptions need attention under Order reservations.':'Stock updates when marketplace imports are saved.'}`:'Automatic stock tracking is paused. Enable it under Order reservations → Stock tracking settings.';
}
function purchasesPage(){
 const bills=business.bills.filter(b=>matches(b.invoice,b.supplier,b.notes));
 $('#content').innerHTML=`<div class="cards">${card('Supplier dues',rupees(business.totals.supplier_due),'Net balances owed to suppliers')}${card('Supplier advances',rupees(business.totals.supplier_advance),'Net credit balances with suppliers')}${card('Purchases',business.bills.filter(b=>!b.opening_supplier_balance).length,'Drafts do not affect supplier dues')}</div><section class="panel"><div class="section-heading"><h2>Purchases &amp; opening balances</h2><div class="toolbar"><button id="new-bill" class="primary">+ Upload / enter bill</button><button id="new-uninvoiced">+ Purchase without invoice</button></div></div>${searchBox('Search reference or supplier')}${table(['Reference / supplier','Date / due','Total','Paid / credit','Outstanding','Status',''],bills.map(b=>`<tr><td>${esc(b.invoice)}<small>${esc(b.supplier)}${b.opening_supplier_balance?' · Opening balance':b.without_invoice?' · No invoice':''}</small></td><td>${esc(b.occurred_on)}<small>Due ${esc(b.due_on)}</small></td><td>${rupees(b.total)}</td><td>${rupees(b.paid)}<small>Credit ${rupees(b.credit)}</small></td><td>${b.confirmed?rupees(b.outstanding):'—'}</td><td>${b.cancelled?'Cancelled':b.confirmed?'Confirmed':'Draft'}</td><td><button data-bill="${b.id}">Open</button>${b.cancelled||b.opening_supplier_balance?'':` <button data-edit-bill="${esc(b.id)}">Edit</button>`}</td></tr>`).join(''))}</section><section class="panel"><div class="section-heading"><h2>Suppliers</h2><div class="toolbar"><button id="new-supplier">+ Add supplier</button><button id="new-opening-supplier">+ Opening supplier balance</button></div></div>${table(['Supplier','Contact','Net due / (advance)','Unallocated payments',''],business.suppliers.map(s=>`<tr><td>${esc(s.name)}<small>${esc(s.notes)}</small></td><td>${esc(s.phone)}</td><td>${rupees(s.balance)}</td><td>${rupees(s.unallocated)}</td><td><button data-edit-supplier="${esc(s.id)}">Edit</button>${s.expense_billed?` <button data-supplier-expenses="${esc(s.id)}">Linked expenses</button>`:''}${supplierAdvanceAvailable(s)>0?` <button data-apply-oldest="${esc(s.id)}">Apply advance to oldest</button>`:''}</td></tr>`).join(''))}</section>`;
 $('#new-bill').onclick=()=>purchaseEditor();$('#new-uninvoiced').onclick=()=>purchaseEditor(null,true);$('#new-supplier').onclick=()=>supplierEditor();$('#new-opening-supplier').onclick=()=>openingSupplierEditor();
 document.querySelectorAll('[data-bill]').forEach(b=>b.onclick=()=>billDetail(business.bills.find(x=>x.id===b.dataset.bill)));
 document.querySelectorAll('[data-edit-bill]').forEach(button=>button.onclick=()=>purchaseEditor(business.bills.find(b=>b.id===button.dataset.editBill)));
 document.querySelectorAll('[data-apply-oldest]').forEach(button=>button.onclick=()=>applyOldestAdvance(business.suppliers.find(s=>s.id===button.dataset.applyOldest)));
 document.querySelectorAll('[data-supplier-expenses]').forEach(button=>button.onclick=()=>supplierExpenses(business.suppliers.find(s=>s.id===button.dataset.supplierExpenses)));
 document.querySelectorAll('[data-edit-supplier]').forEach(button=>button.onclick=()=>supplierEditor(business.suppliers.find(s=>s.id===button.dataset.editSupplier)));
}
function openingSupplierEditor(){
 if(!business.suppliers.length){notice('Add a supplier first.',true);return;}
 bizEditor('Opening supplier balance','opening_supplier_balance',`<div class="fields"><label>Supplier<select name="supplier_id" required>${options(business.suppliers,'name','Choose supplier')}</select></label><label>Amount still owed (₹)<input name="amount" type="number" step="0.01" min="0.01" required></label><label>Payment due date (optional)<input name="due_on" type="date"></label></div><label>Notes<input name="notes" placeholder="Balance agreed with supplier, for example"></label><p class="small-note">Use your cutover date as the effective date. Enter only the amount still owed on that date. Saving adds a supplier due and leaves stock and cash balances unchanged.</p>`);
}
function supplierAdvanceAvailable(supplier){
 const due=business.bills.filter(b=>b.supplier_id===supplier.id&&b.confirmed).reduce((total,b)=>total+b.outstanding,0);
 return Math.min(supplier.unallocated,due);
}
function applyOldestAdvance(supplier){
 const available=supplierAdvanceAvailable(supplier)/100;
 bizEditor('Apply supplier advance to oldest bills','allocate_advance',`<p>${esc(supplier.name)} · Unallocated payments: ${rupees(supplier.unallocated)}</p><label>Amount to apply (₹)<input name="amount" type="number" step="0.01" min="0.01" max="${available}" value="${available.toFixed(2)}" required></label><p class="small-note">Applies existing credit in invoice date order. No cash moves.</p>`,
  {supplier_id:supplier.id,oldest_first:true});
}
function supplierEditor(supplier=null){
 bizEditor(supplier?'Edit supplier':'Add supplier',supplier?'edit_supplier':'supplier',
  `<div class="fields"><label>Supplier name<input name="name" value="${esc(supplier?.name||'')}" required></label><label>Phone<input name="phone" value="${esc(supplier?.phone||'')}"></label></div><label>Notes<input name="notes" value="${esc(supplier?.notes||'')}"></label>`,
  supplier?{supplier_id:supplier.id}:{});
}
function purchaseLine(l={}){return `<div class="purchase-line"><label>Master product<select class="purchase-product" required>${productOptions(l.product_id)}</select>${l.sku?`<small>Source SKU: ${esc(l.sku)}</small>`:''}</label><label>Billed quantity<input class="purchase-quantity" type="number" min="1" step="1" value="${esc(l.quantity||1)}" required></label>${['rate','discount','tax','freight'].map(k=>`<label>${{rate:'Unit cost ₹',discount:'Line discount ₹',tax:'Line tax ₹',freight:'Line freight ₹'}[k]}<input class="purchase-${k}" type="number" min="0" step="0.01" value="${esc(l[k]||0)}" required></label>`).join('')}<button type="button" data-remove-row>Remove</button></div>`;}
function purchaseEditor(existing=null,withoutInvoice=Boolean(existing?.without_invoice)){
 if(!business.suppliers.length||!data.products.length){notice('Add a supplier and master products before entering a purchase.',true);return;}
 const locked=Boolean(existing?.confirmed_on||existing?.confirmed);
 const invoiceFields=existing?`<div class="fields"><label>${withoutInvoice?'Purchase reference':'Invoice number'}<input name="invoice" value="${esc(existing.invoice)}" ${withoutInvoice?'readonly':''} required></label><label>${withoutInvoice?'Purchase date':'Invoice date'}<input name="invoice_date" type="date" max="${esc(meta.today)}" value="${esc(existing.occurred_on)}" required ${locked?'disabled':''}></label></div>`:'';
 const billFreight=existing?.lines.reduce((total,line)=>total+(line.bill_freight||0),0)||0;
 let uploaded={},uploading=false;
 bizEditor(withoutInvoice?(existing?'Edit purchase':'Purchase without invoice'):(existing?'Edit purchase bill':'Review purchase bill'),existing?'edit_bill':'draft',`${invoiceFields}<div class="fields"><label>Supplier<select name="supplier_id" required ${locked?'disabled':''}>${options(business.suppliers,'name','Choose supplier',existing?.supplier_id)}</select></label><label>Payment due date<input name="due_on" type="date" value="${esc(existing?.due_on||'')}"></label></div><label>${existing?.filename?'Replace attachment':withoutInvoice?'Supporting document (optional)':'Original bill'} (PDF, image or CSV, max 5 MB)<input id="bill-upload" type="file" accept=".pdf,.png,.jpg,.jpeg,.csv"></label><p id="upload-status" class="small-note">${existing?.filename?`Current attachment: ${esc(existing.filename)}`:locked?'':'CSV columns: sku, quantity, rate. Optional: discount, tax, freight.'}</p>${locked?'<p class="small-note">Supplier, invoice date, and line items are locked after confirmation.</p>':`<div id="purchase-lines">${existing?existing.lines.map(l=>purchaseLine({...l,...Object.fromEntries(['rate','discount','tax','freight'].map(k=>[k,l[k]/100]))})).join(''):purchaseLine()}</div><button id="add-purchase-line" type="button">+ Add product</button><label>Bill freight (₹, optional)<input id="bill-freight" name="bill_freight" type="number" min="0" step="0.01" value="${billFreight?billFreight/100:''}"></label><p class="small-note">Enter freight charged for the whole bill here. Include any freight already entered on individual lines only once.</p><p id="bill-total" class="hint"></p>`}<label>Notes<input name="notes" value="${esc(existing?.notes||'')}"></label>${existing?'':'<label><input id="receive-on-save" type="checkbox" checked> All purchase quantities arrived in sellable condition</label><p class="small-note">Saving adds these quantities to sellable stock on the effective date. For partial or damaged deliveries, clear the checkbox and record the actual receipt separately.</p>'}`,existing?{bill_id:existing.id}:{without_invoice:withoutInvoice},async(form,v)=>{
  if(uploading)throw Error('Wait for the attachment to finish loading');
  if(!existing&&$('#receive-on-save').checked)v.action='purchase';
  if(!locked)v.items=[...form.querySelectorAll('.purchase-line')].map(row=>Object.fromEntries(['product_id','quantity','rate','discount','tax','freight'].map(k=>[k,row.querySelector('.purchase-'+(k==='product_id'?'product':k)).value])));
  return {...v,...uploaded};
 });
 const total=()=>{let n=Number($('#bill-freight').value||0);document.querySelectorAll('.purchase-line').forEach(row=>{const v=k=>Number(row.querySelector('.purchase-'+k).value||0);n+=v('quantity')*v('rate')-v('discount')+v('tax')+v('freight');});$('#bill-total').textContent='Purchase total: '+rupees(Math.round(n*100));};
 const wire=()=>{wireRemove();document.querySelectorAll('.purchase-line input').forEach(e=>e.oninput=total);document.querySelectorAll('[data-remove-row]').forEach(b=>b.onclick=()=>{b.parentElement.remove();total();});total();};
 if(!locked){$('#bill-freight').oninput=total;$('#add-purchase-line').onclick=()=>{$('#purchase-lines').insertAdjacentHTML('beforeend',purchaseLine());wire();};wire();}
 if(!existing){
  const mode=$('#receive-on-save');
  const updateSaveLabel=()=>{$('#save').textContent=mode.checked?'Save and add stock':'Save draft';};
  mode.onchange=updateSaveLabel;updateSaveLabel();
 }
 $('#bill-upload').onchange=async e=>{const file=e.target.files[0];uploaded={};if(!file)return;
  uploading=true;$('#save').disabled=true;$('#upload-status').textContent='Reading attachment…';
  try{if(file.size>5*1024*1024)throw Error('Maximum attachment size is 5 MB');const bytes=new Uint8Array(await file.arrayBuffer());let binary='';for(let i=0;i<bytes.length;i+=16384)binary+=String.fromCharCode(...bytes.subarray(i,i+16384));uploaded={filename:file.name,attachment:btoa(binary)};
   if(!locked&&file.name.toLowerCase().endsWith('.csv')){const preview=await api('/api/bill/preview',uploaded);$('#purchase-lines').innerHTML=preview.items.map(purchaseLine).join('');wire();$('#upload-status').textContent=preview.unmapped.length?'Review required: map these source SKUs: '+preview.unmapped.join(', '):'Lines extracted. Review products, quantities and amounts before saving.';}
   else $('#upload-status').textContent='Original attached.';
  }catch(err){uploaded={};e.target.value='';$('#upload-status').textContent=err.message;}finally{uploading=false;$('#save').disabled=false;}
 };
}
function billDetail(b){
 const lines=b.lines.map(l=>`<tr><td>${esc(masterName(l.product_id))}</td><td>${l.quantity}</td><td>${b.received[l.product_id]||0}</td><td>${b.returned[l.product_id]||0}</td><td>${rupees(l.total)}</td></tr>`).join('');
 const freight=b.lines.reduce((total,line)=>total+(line.bill_freight||0),0);
 const related=business.events.filter(e=>e.payload.bill_id===b.id||e.payload.allocations?.some(a=>a.bill_id===b.id));
 openEditor(b.opening_supplier_balance?'Opening supplier balance':'Purchase '+b.invoice,`<p>${esc(b.supplier)} · ${esc(b.occurred_on)} · ${rupees(b.total)}${b.without_invoice?' · No invoice':''}</p><p>Due date ${esc(b.due_on)}${b.notes?' · '+esc(b.notes):''}</p>${b.opening_supplier_balance?'':table(['Product','Billed','Received','Returned','Total'],lines)}${freight?`<p>Bill freight ${rupees(freight)}</p>`:''}<p>Paid ${rupees(b.paid)} · credit ${rupees(b.credit)} · outstanding ${rupees(b.outstanding)}</p>${b.filename?`<a class="secondary" href="/api/bill/attachment?id=${encodeURIComponent(b.id)}">Download ${esc(b.filename)}</a>`:''}<div class="toolbar">${!b.confirmed?'<button type="button" id="confirm-bill" class="primary">Confirm bill</button>':(b.opening_supplier_balance?'':'<button type="button" id="receive-bill" class="primary">Receive goods</button><button type="button" id="return-bill">Return to supplier</button>')+'<button type="button" id="pay-bill">Record payment</button><button type="button" id="allocate-bill">Apply advance</button>'}</div><h3>Linked history</h3>${table(['Date','Action','Reference','Payment source','Amount applied','Notes'],related.map(e=>`<tr><td>${esc(e.occurred_on)}</td><td>${esc(e.kind.replaceAll('_',' '))}</td><td>${esc(e.reference)}${!e.voided&&['receive','supplier_return'].includes(e.kind)?`<button type="button" data-void-event="${e.id}">Reverse</button>`:''}</td><td>${esc(purchasePaymentSource(e))}</td><td>${purchasePaymentAmount(e,b.id)}</td><td>${esc(e.payload.notes||'')}${e.voided?'<small>Reversed</small>':''}</td></tr>`).join(''))}`,async()=>{});wireVoids();$('#save').hidden=true;
 if(b.cancelled){$('#editor-fields .toolbar').innerHTML='<p>Cancelled record retained for audit.</p>';return;}
 if(!b.opening_supplier_balance){const edit=document.createElement('button');edit.type='button';edit.textContent=b.without_invoice?'Edit purchase':'Edit bill';$('#editor-fields .toolbar').append(edit);edit.onclick=()=>purchaseEditor(b);}
 const cancelBill=document.createElement('button');cancelBill.type='button';cancelBill.textContent=b.opening_supplier_balance?'Cancel opening balance':'Cancel bill';$('#editor-fields .toolbar').append(cancelBill);cancelBill.onclick=()=>{ $('#dialog').close();bizEditor(b.opening_supplier_balance?'Cancel opening supplier balance':'Cancel purchase bill','void_bill','<p>Reverse linked receipts and payments first. The original record stays in history.</p><label>Reason<input name="notes" required></label>',{bill_id:b.id});};
 if(!b.confirmed){
  $('#confirm-bill').onclick=()=>{ $('#dialog').close();bizEditor('Confirm purchase bill','confirm',`<p>Confirm ${esc(b.invoice)} for ${rupees(b.total)}. This creates supplier dues. Receive goods separately after checking the delivery.</p>`,{bill_id:b.id});};
 }
 else{
  if(!b.opening_supplier_balance){
   $('#receive-bill').disabled=b.lines.every(line=>b.received[line.product_id]>=line.quantity);
  $('#receive-bill').onclick=()=>receiptEditor(b,false);$('#return-bill').onclick=()=>receiptEditor(b,true);
  }
  $('#pay-bill').disabled=b.outstanding<=0;$('#pay-bill').onclick=()=>purchasePaymentEditor(b);$('#allocate-bill').onclick=()=>bizEditor('Apply supplier advance','allocate_advance',`<p>Apply an existing unallocated payment to ${esc(b.invoice)}. This does not move cash again.</p><label>Amount ₹<input name="amount" type="number" step="0.01" min="0.01" required></label>`,{bill_id:b.id,supplier_id:b.supplier_id});
 }
}
function purchasePaymentSource(event){
 if(event.kind==='allocate_advance')return 'Supplier advance';
 if(event.kind!=='supplier_payment')return '';
 const account=business.cash_accounts.find(a=>a.id===event.payload.account_id);
 return [account?.name,event.payload.payment_method].filter(Boolean).join(' · ');
}
function purchasePaymentAmount(event,billId){
 if(event.kind==='allocate_advance'&&event.payload.bill_id===billId)return rupees(event.payload.amount);
 const allocation=event.payload.allocations?.find(a=>a.bill_id===billId);
 return allocation?rupees(allocation.amount):'';
}
function purchasePaymentEditor(bill){
 if(!business.cash_accounts.length){$('#dialog').close();notice('Add a cash or bank account in Payments & expenses first.',true);return;}
 bizEditor('Record purchase payment','supplier_payment',`<p>${esc(bill.supplier)} · ${esc(bill.invoice)} · Due ${rupees(bill.outstanding)}</p>
 <div class="fields"><label>Paid from<select name="account_id" required>${options(business.cash_accounts)}</select></label><label>Payment method<select name="payment_method"><option value="">Choose (optional)</option>${['Cash','UPI','Bank transfer','Card','Cheque','Other'].map(method=>`<option>${method}</option>`).join('')}</select></label>
 <label>Amount paid (₹)<input name="amount" type="number" min="0.01" max="${bill.outstanding/100}" step="0.01" value="${(bill.outstanding/100).toFixed(2)}" required></label></div><label>Notes<input name="notes"></label>`,{supplier_id:bill.supplier_id},async(form,value)=>({...value,allocations:[{bill_id:bill.id,amount:value.amount}]}));
}
function receiptEditor(b,returned){
 $('#dialog').close();
 bizEditor(returned?'Return goods to supplier':'Confirm goods received',returned?'supplier_return':'receive',`<p>${esc(b.invoice)} · Enter actual units only. Zero skips a product.</p>${b.lines.map(l=>{const limit=returned?b.received[l.product_id]-b.returned[l.product_id]:l.quantity-b.received[l.product_id];return `<div class="receipt-line" data-product="${l.product_id}"><label>${esc(masterName(l.product_id))}<input class="receipt-quantity" type="number" min="0" max="${limit}" step="1" value="0" required><small>Remaining: ${limit}</small></label><label>Condition<select class="receipt-bucket"><option value="sellable">Sellable</option><option value="damaged">Damaged</option></select></label></div>`;}).join('')}${returned?'<label>Supplier credit amount ₹<input name="credit" type="number" min="0" step="0.01" value="0" required></label><p class="small-note">Credit reduces this bill. A zero-credit return records physical goods only.</p>':''}`,{bill_id:b.id},async(form,v)=>({...v,items:[...form.querySelectorAll('.receipt-line')].filter(r=>Number(r.querySelector('.receipt-quantity').value)>0).map(r=>({product_id:r.dataset.product,quantity:r.querySelector('.receipt-quantity').value,bucket:r.querySelector('.receipt-bucket').value}))}));
}
function ordersPage(){
 $('#content').innerHTML=trackingPanel()+cutoverPanel()+`<section class="panel"><div class="section-heading"><h2>Order allocations</h2><button id="review-marketplace">View sync details</button><button id="new-reservation" class="primary">+ Allocate stock</button></div><p class="hint">Automatic tracking handles mapped marketplace orders after the saved start date. Use manual allocation only for orders outside that feed. Do not record the same order twice.</p>${table(['Order / account','Listing','Units','Allocated','State',''],business.reservations.filter(r=>matches(r.reference,r.account,r.seller_sku)).map(r=>`<tr><td>${esc(r.reference)}<small>${esc(r.account)}</small></td><td>${esc(r.seller_sku)}</td><td>${r.quantity}</td><td>${esc(r.occurred_on)}${r.tracking_source?`<small>Automatic · ${esc(r.tracking_source.date_basis)}</small>`:''}</td><td>${esc(r.state)}</td><td>${r.state==='allocated'?`<button data-dispatch="${r.id}">Dispatch</button><button data-release="${r.id}">Release</button>`:''}</td></tr>`).join(''))}</section>`;
 $('#cutover-settings').onclick=cutoverEditor;$('#cutover-review').onclick=()=>cutoverReviewEditor().catch(error=>notice(error.message,true));
 $('#tracking-settings').onclick=trackingEditor;$('#review-marketplace').onclick=marketplaceEditor;$('#new-reservation').onclick=()=>bizEditor('Allocate stock to order','reserve',`<div class="fields"><label>Mapped listing<select name="listing_id" required>${options(data.listings.map(l=>({...l,name:l.account_name+' · '+l.seller_sku+' · available '+l.can_fulfil})))}</select></label><label>Listing units<input name="quantity" type="number" min="1" step="1" value="1" required></label></div>`);
 for(const [selector,action,title] of [['dispatch','dispatch_reserved','Dispatch allocated order'],['release','release','Release allocated stock']])document.querySelectorAll(`[data-${selector}]`).forEach(button=>button.onclick=()=>{const r=business.reservations.find(r=>r.id===button.dataset[selector]);bizEditor(title,action,`<p>${esc(r.reference)} · ${r.quantity} × ${esc(r.seller_sku)}. ${action==='release'?'Physical stock stays unchanged.':'Physical stock will decrease using the components saved when allocated.'}</p>`,{reservation_id:r.id});});
}
const cashKinds={opening_cash:'Opening cash/bank balance',supplier_payment:'Supplier payment / advance',supplier_refund:'Supplier advance refund',expense_payment:'Pay business expense',owner_in:'Owner contribution',owner_out:'Owner withdrawal',transfer:'Transfer between accounts',income:'Other business income',settlement:'Marketplace settlement'};
function linkExpenseSupplier(expense){
 bizEditor('Link expense to supplier','link_expense_supplier',`<p>${esc(expense.reference)} · ${esc(expense.payee)} · ${rupees(expense.amount)}</p>
 <label>Supplier<select name="supplier_id">${options(business.suppliers,'name','No supplier linked',expense.supplier_id)}</select></label>
 <p class="small-note">The expense and its existing payments will appear in the supplier ledger.</p>`,{expense_id:expense.id});
}
function supplierExpenses(supplier){
 const expenses=business.expenses.filter(x=>x.supplier_id===supplier.id);
 const rows=expenses.map(x=>{
  const payments=business.events.filter(e=>e.kind==='expense_payment'&&!e.voided&&e.payload.expense_id===x.id);
  const history=payments.map(e=>`<small>${esc(e.occurred_on)} · ${esc(e.reference)} · ${rupees(e.payload.amount)} · ${esc(business.cash_accounts.find(a=>a.id===e.payload.account_id)?.name)}</small>`).join('');
  return `<tr><td>${esc(x.reference)}<small>${esc(x.occurred_on)} · ${esc(x.category)}</small></td><td>${rupees(x.amount)}</td><td>${rupees(x.paid)}${history}</td><td>${rupees(x.outstanding)}</td></tr>`;
 }).join('');
 openEditor(supplier.name+' · Linked expenses',table(['Expense','Amount','Payments','Outstanding'],rows),async()=>{});
 $('#save').hidden=true;
}
function expenseSection(packaging){
 const expenses=business.expenses.filter(expense=>Boolean(expense.packaging_supplies)===packaging);
 const title=packaging?'Packaging supplies':'Business expenses';
 return `<section class="panel"><div class="section-heading"><h2>${title}</h2><button id="${packaging?'new-packaging':'new-expense'}">${packaging?'+ Record packaging purchase':'+ Record expense'}</button></div>
 ${packaging?'<p class="small-note">Record the supplier amount here, then use Pay to deduct it from your cash or bank balance. Per-order packing costs cover packaging in marketplace profit.</p>':''}
 ${table(['Date / reference','Category / payee','Amount','Paid','Due',''],expenses.map(x=>`<tr><td>${esc(x.occurred_on)}<small>${esc(x.reference)}</small></td><td>${esc(x.category)}<small>${esc(x.payee)}</small>${x.supplier_id?`<small>Supplier: ${esc(business.suppliers.find(s=>s.id===x.supplier_id)?.name)}</small>`:''}</td><td>${rupees(x.amount)}</td><td>${rupees(x.paid)}</td><td>${rupees(x.outstanding)}</td><td><button data-link-expense="${esc(x.id)}">${x.supplier_id?'Change supplier':'Link supplier'}</button> ${x.outstanding?`<button data-pay-expense="${x.id}">Pay</button>`:''}</td></tr>`).join(''))}</section>`;
}
function expenseEditor(packaging=false){
 const category=packaging?'':'<label>Category<input name="category" list="expense-categories" required><datalist id="expense-categories">'+['Rent','Packaging services','Shipping','Salary','Software','Advertising','Utilities','Repairs','Other'].map(c=>`<option value="${c}">`).join('')+'</datalist></label>';
 bizEditor(packaging?'Record packaging purchase':'Record business expense','expense',
  `<div class="fields">${category}<label>Payee<input name="payee" required></label><label>Supplier (optional)<select name="supplier_id">${options(business.suppliers,'name','No supplier linked')}</select></label><label>Amount (₹)<input name="amount" type="number" step="0.01" min="0.01" required></label><label>Notes<input name="notes"></label></div><p class="small-note">Record payment separately when paid.</p>`,
  packaging?{category:'Packaging supplies'}:{});
}
function financePage(){
 $('#content').innerHTML=`<div class="cards">${card('Cash & bank',rupees(business.totals.cash),'Recorded balances, including opening funds')}${card('Unlinked expense dues',rupees(business.totals.expense_due),'Linked expenses appear in supplier dues')}${card('Business expenses',rupees(business.totals.expenses),'Excludes packaging supplies and inventory purchases')}</div><section class="panel"><div class="section-heading"><h2>Cash & bank accounts</h2><button id="new-cash-account">+ Add account</button></div>${table(['Account','Balance'],business.cash_accounts.map(a=>`<tr><td>${esc(a.name)}</td><td>${rupees(a.balance)}</td></tr>`).join(''))}<button id="new-money" class="primary">+ Record money movement</button></section>${expenseSection(false)}${expenseSection(true)}${moneyHistoryPanel()}`;
 wireMoneyHistory();
 $('#new-cash-account').onclick=()=>bizEditor('Add cash / bank account','cash_account','<label>Account name<input name="name" required placeholder="Business bank, Cash, UPI account"></label><p class="small-note">Record its opening balance separately. Transfers between your own accounts are not income.</p>');
 $('#new-money').onclick=()=>moneyEditor();
 $('#new-expense').onclick=()=>expenseEditor();$('#new-packaging').onclick=()=>expenseEditor(true);
 document.querySelectorAll('[data-link-expense]').forEach(button=>button.onclick=()=>linkExpenseSupplier(business.expenses.find(x=>x.id===button.dataset.linkExpense)));
 document.querySelectorAll('[data-pay-expense]').forEach(b=>b.onclick=()=>moneyEditor('expense_payment',b.dataset.payExpense));
}

const moneyHistoryFilters={query:'',kind:'',account:'',status:'',from:'',to:''};
const allocationLabels={oldest:'Oldest bills first',manual:'Choose bills manually',advance:'Keep as supplier advance'};
function moneyHistoryPanel(){
 const filters=moneyHistoryFilters;
 const types=Object.entries(cashKinds).map(([id,name])=>({id,name}));
 return `<section class="panel"><h2>Money movement history</h2>
 <div class="toolbar">
  <input id="money-query" type="search" aria-label="Search money movements" placeholder="Search reference, supplier, account or notes" value="${esc(filters.query)}">
  <label>Type<select id="money-kind">${options(types,'name','All types',filters.kind)}</select></label>
  <label>Account<select id="money-account">${options(business.cash_accounts,'name','All accounts',filters.account)}</select></label>
  <label>Status<select id="money-status">${options([{id:'active',name:'Recorded'},{id:'reversed',name:'Reversed'}],'name','All statuses',filters.status)}</select></label>
  <label>From<input id="money-from" type="date" value="${esc(filters.from)}"></label>
  <label>To<input id="money-to" type="date" value="${esc(filters.to)}"></label>
 </div><div id="money-history-rows"></div></section>`;
}
function moneyHistoryEntries(){
 const index=rows=>new Map(rows.map(row=>[row.id,row]));
 const accounts=index(business.cash_accounts),suppliers=index(business.suppliers);
 const selling=index(data.accounts),bills=index(business.bills),events=index(business.events);
 const reversals=new Map(business.events.filter(e=>e.kind==='void').map(e=>[e.payload.event_id,e]));
 const name=(rows,id)=>rows.get(id)?.name||id;
 return business.events.filter(e=>Object.hasOwn(cashKinds,e.kind)).map(event=>{
  const p=event.payload,from=name(accounts,p.account_id),to=name(accounts,p.to_account_id);
  const supplier=name(suppliers,p.supplier_id),sellingAccount=name(selling,p.selling_account_id);
  const expense=events.get(p.expense_id),reversal=reversals.get(event.id);
  const status=event.voided?'Reversed':'Recorded';
  const allocations=(p.allocations||[]).map(a=>({reference:bills.get(a.bill_id)?.invoice||a.bill_id,amount:a.amount}));
  const unallocated=p.amount-allocations.reduce((total,a)=>total+a.amount,0);
  const fields=[
   ['Effective date',event.occurred_on],['Reference',event.reference],['Type',cashKinds[event.kind]],['Status',status],
   ['Amount',rupees(p.amount)],[to?'From account':'Cash / bank account',from],['To account',to],
   ['Supplier',supplier],['Payment method',p.payment_method],['Category / reason',p.category],
   ['Expense reference',expense?.reference||p.expense_id],['Expense category',expense?.payload.category],['Payee',expense?.payload.payee],
   ['Selling account',sellingAccount],['Fees deducted',p.fees===undefined?null:rupees(p.fees)],
   ['Allocation method',allocationLabels[p.allocation_mode]],['Originally unallocated',event.kind==='supplier_payment'?rupees(unallocated):null],
   ['Notes',p.notes],['Reversal reference',reversal?.reference],['Reversal date',reversal?.occurred_on],['Reversal reason',reversal?.payload.notes]
  ].filter(([,value])=>value!==undefined&&value!==null&&value!=='');
  return {event,status,account:to?[from,to].join(' → '):from,related:supplier||expense?.payload.payee||sellingAccount||p.category,
   allocations,fields,searchText:[...fields.map(([,value])=>value),...allocations.map(a=>a.reference),p.amount/100].join(' ').toLowerCase()};
 });
}
function filteredMoneyHistory(entries,filters){
 const query=filters.query.trim().toLowerCase(),account=filters.account;
 return entries.filter(({event,searchText})=>
  (!query||searchText.includes(query))&&(!filters.kind||event.kind===filters.kind)&&
  (!account||event.payload.account_id===account||event.payload.to_account_id===account)&&
  (!filters.status||(event.voided?'reversed':'active')===filters.status)&&
  (!filters.from||event.occurred_on>=filters.from)&&(!filters.to||event.occurred_on<=filters.to));
}
function moneyHistoryDetail(entry){
 const fields=entry.fields.map(([label,value])=>`<dt>${esc(label)}</dt><dd>${esc(value)}</dd>`).join('');
 const allocations=entry.allocations.length?`<h3>Bill allocations</h3>${table(['Bill reference','Amount applied'],entry.allocations.map(a=>`<tr><td>${esc(a.reference)}</td><td>${rupees(a.amount)}</td></tr>`).join(''))}`:'';
 openEditor('Money movement details',`<dl>${fields}</dl>${allocations}`,async()=>{});
 $('#save').hidden=true;
}
function wireMoneyHistory(){
 const entries=moneyHistoryEntries();
 const renderRows=()=>{
  const rows=filteredMoneyHistory(entries,moneyHistoryFilters);
  $('#money-history-rows').innerHTML=rows.length?table(['Date / reference','Type','Account','Related to','Amount','Status',''],rows.map(({event,account,related,status})=>`
   <tr><td>${esc(event.occurred_on)}<small>${esc(event.reference)}</small></td><td>${esc(cashKinds[event.kind])}</td>
   <td>${esc(account||'—')}</td><td>${esc(related||'—')}${event.payload.notes?`<small>${esc(event.payload.notes)}</small>`:''}</td><td>${rupees(event.payload.amount)}</td>
   <td>${status}</td><td><button type="button" data-money-detail="${esc(event.id)}">Details</button>
   ${event.voided?'':`<button type="button" data-void-event="${esc(event.id)}">Reverse</button>`}</td></tr>`).join('')):'<p class="empty">No money movements match.</p>';
  document.querySelectorAll('[data-money-detail]').forEach(button=>button.onclick=()=>moneyHistoryDetail(rows.find(row=>row.event.id===button.dataset.moneyDetail)));
  wireVoids();
 };
 for(const key of Object.keys(moneyHistoryFilters)){
  const input=$('#money-'+key);
  input[key==='query'?'oninput':'onchange']=()=>{moneyHistoryFilters[key]=input.value;renderRows();};
 }
 renderRows();
}
function moneyEditor(kind='supplier_payment',expenseId=''){
 if(!business.cash_accounts.length){notice('Add a cash or bank account first.',true);return;}
 if($('#dialog').open)$('#dialog').close();
 bizEditor('Record money movement',kind,`<div class="fields"><label>Type<select name="money_kind">${Object.entries(cashKinds).map(([k,v])=>`<option value="${k}" ${k===kind?'selected':''}>${v}</option>`).join('')}</select></label><label>Cash / bank account<select name="account_id" required>${options(business.cash_accounts)}</select></label><label>Amount ₹<input name="amount" type="number" step="0.01" min="0.01" required></label></div><div id="money-specific"></div><label>Notes<input name="notes"></label><p class="small-note">Any payment amount left after allocation stays available as a supplier advance.</p>`,{},async(form,v)=>{
  v.action=form.elements.money_kind.value;delete v.money_kind;
  if(v.action==='supplier_payment'){
   if(v.allocation_mode==='manual')v.allocations=[...form.querySelectorAll('[data-allocation]')].filter(e=>Number(e.value)>0).map(e=>({bill_id:e.dataset.allocation,amount:e.value}));
   if(v.allocation_mode==='advance')v.allocations=[];

  }
  return v;
 });
 const renderFields=()=>{const k=$('#editor').elements.money_kind.value;let html='';
  const reference=$('#editor').elements.reference;
  reference.required=k==='settlement';
  reference.placeholder=reference.required?'Enter payout reference':'Leave blank to generate a reference';
  $('#reference-label span').textContent=reference.required?'Payout reference':'Reference (optional)';
  if(['supplier_payment','supplier_refund'].includes(k))html=`<label>Supplier<select name="supplier_id" required>${options(business.suppliers,'name','Choose supplier')}</select></label>`;
  if(k==='supplier_payment')html+='<label>Apply payment<select name="allocation_mode"><option value="oldest">Oldest bills first</option><option value="manual">Choose bills manually</option><option value="advance">Keep as supplier advance</option></select></label><div id="payment-allocations"></div>';
  if(k==='expense_payment')html=`<label>Expense<select name="expense_id" required>${options(business.expenses.filter(x=>x.outstanding).map(x=>({...x,name:x.reference+' · '+x.payee+' · due '+rupees(x.outstanding)})),'name','Choose expense',expenseId)}</select></label>`;
  if(k==='transfer')html=`<label>Destination account<select name="to_account_id" required>${options(business.cash_accounts)}</select></label>`;
  if(['owner_in','owner_out','income'].includes(k))html='<label>Category / reason<input name="category" required></label>';
  if(k==='settlement')html=`<div class="fields"><label>Selling account<select name="selling_account_id" required>${options(data.accounts)}</select></label><label>Fees deducted ₹<input name="fees" type="number" step="0.01" min="0" value="0" required></label></div><p class="small-note">Amount above is the net bank deposit. Fees are a separate expense. Use the payout reference; do not enter the same payout or fees again in Expenses.</p>`;
  $('#money-specific').innerHTML=html;
  if(k==='supplier_payment'){
   const allocations=()=>{$('#payment-allocations').innerHTML=$('#editor').elements.allocation_mode.value!=='manual'?'':business.bills.filter(b=>b.confirmed&&b.supplier_id===$('#editor').elements.supplier_id.value&&b.outstanding>0).map(b=>`<label>${esc(b.invoice)} · due ${rupees(b.outstanding)}<input data-allocation="${b.id}" type="number" min="0" max="${b.outstanding/100}" step="0.01" value="0"></label>`).join('');};$('#editor').elements.supplier_id.onchange=allocations;$('#editor').elements.allocation_mode.onchange=allocations;allocations();
  }
 };$('#editor').elements.money_kind.onchange=renderFields;renderFields();
}
function eventTable(events){return table(['Date / reference','Type','Amount','Notes / correction'],events.map(e=>`<tr><td>${esc(e.occurred_on)}<small>${esc(e.reference)}</small></td><td>${esc(cashKinds[e.kind]||e.kind.replaceAll('_',' '))}</td><td>${e.payload.amount!==undefined?rupees(e.payload.amount):'—'}</td><td>${esc(e.payload.notes||'')}${e.voided?'<small>Reversed</small>':(['expense','opening_cash','supplier_payment','supplier_refund','expense_payment','owner_in','owner_out','income','transfer','settlement','allocate_advance','receive','supplier_return'].includes(e.kind)?`<button data-void-event="${e.id}">Reverse</button>`:'')}</td></tr>`).join(''));}
function wireVoids(){document.querySelectorAll('[data-void-event]').forEach(b=>b.onclick=()=>bizEditor('Reverse business record','void','<p>The original record remains in history. Related stock and balances will be offset together. Reverse dependent payments or returns first.</p><label>Reason<input name="notes" required></label>',{event_id:b.dataset.voidEvent}));}
function reportsPage(){
 const t=business.totals;
 $('#content').innerHTML=`<div class="cards">${card('Cash & bank',rupees(t.cash),'Cash balance is not business profit')}${card('Supplier dues',rupees(t.supplier_due),'After payments and supplier credits')}${card('Unlinked expense dues',rupees(t.expense_due),'Linked expenses appear in supplier dues')}${card('Operating expenses + settlement fees',rupees((t.expenses||0)+(t.settlement_fees||0)),'Excludes packaging supplies, stock purchases and owner withdrawals')}${card('Packaging purchases',rupees(t.packaging_purchases),'Tracked separately from per-order packing costs')}</div><section class="panel"><h2>Supplier statement</h2>${table(['Supplier','Purchases less credits','Linked expenses','Payments less refunds','Net due / (advance)'],business.suppliers.map(s=>`<tr><td>${esc(s.name)}</td><td>${rupees(s.billed)}</td><td>${rupees(s.expense_billed)}</td><td>${rupees(s.paid+(s.expense_paid||0))}</td><td>${rupees(s.balance)}</td></tr>`).join(''))}</section><section class="panel"><h2>Activity through ${esc(business.as_of)}</h2>${eventTable(business.events.filter(e=>matches(e.reference,e.kind,e.payload.notes)))}</section><section class="panel"><h2>Cash flow through the selected date</h2><p>Money received: ${rupees(t.cash_in)} · money paid: ${rupees(t.cash_out)} · net movement: ${rupees((t.cash_in||0)-(t.cash_out||0))}</p><p class="small-note">Excludes opening balances and transfers between your own accounts. Includes owner contributions and withdrawals. This is cash movement, not profit.</p></section><div class="hint">These reports cover records entered here. Marketplace payout imports and sales profitability remain in their marketplace panels. Consolidated sales profit is not calculated here: marketplace revenue, tax, advertising and fees must first be reconciled across the panels.</div>`;
}
function costsPage(){
 const v=business.valuation;
 if(!v){$('#content').textContent='Inventory costs are unavailable.';return;}
 const products=v.products.filter(p=>matches(p.sku,p.name));
 $('#content').innerHTML=`<section class="panel">${searchBox('Search master SKU or product')}<p>${v.complete?'Stock value: '+rupees(v.known_value):'Incomplete valuation. Known cost portion: '+rupees(v.known_value)+'. Some stock has no recorded cost.'}</p>${table(['Master product','On-hand units','Average unit cost','Stock value','Cost status',''],products.map(p=>`<tr><td>${esc(p.sku)}<small>${esc(p.name)}</small></td><td>${p.quantity}</td><td>${p.average_cost===null?'—':rupees(p.average_cost)}</td><td>${p.value===null?'—':rupees(p.value)}</td><td>${p.quantity===0?'No stock on hand':p.complete?'Complete':'Cost missing'}</td><td>${p.missing_cost_sources?.length?`<button data-update-cost="${p.id}">Update cost</button>`:''}</td></tr>`).join(''))}<p class="small-note">Purchase costs include allocated freight and discounts, excluding the tax field. Missing opening or return costs are never treated as zero. Awaiting inspection and wrong goods are excluded until identified and accepted into the ledger.</p></section>`;
 document.querySelectorAll('[data-update-cost]').forEach(button=>button.onclick=()=>stockCostEditor(products.find(p=>p.id===Number(button.dataset.updateCost))));
}
function stockCostEditor(product){
 const sources=product.missing_cost_sources;
 bizEditor('Update stock cost','update_stock_cost',`<p>${esc(product.sku)} · ${esc(product.name)}</p>
 <label>Original stock movement<select name="document_id" required><option value="">Choose movement</option>${sources.map(source=>`<option value="${esc(source.document_id)}">${esc(source.occurred_on)} · ${esc(source.reference)} · ${esc(kinds[source.kind]||source.kind)} · ${source.missing_quantity} units without cost</option>`).join('')}</select></label>
 <div class="fields"><label>Units to update<input name="quantity" type="number" min="1" step="1" required></label><label>Cost per stock unit (₹)<input name="unit_cost" type="number" min="0" step="0.01" required></label></div>
 <label>Notes (optional)<input name="notes"></label><p class="small-note">The cost applies from the date of the original movement. Enter only the number of units you can price.</p>`,{product_id:product.id});
 const form=$('#editor'),movement=form.elements.document_id,quantity=form.elements.quantity;
 const updateLimit=()=>{
  const source=sources.find(source=>source.document_id===movement.value);
  quantity.value='';
  if(source)quantity.max=source.missing_quantity;
  else quantity.removeAttribute('max');
 };
 movement.onchange=updateLimit;
 if(sources.length===1){movement.value=sources[0].document_id;updateLimit();}
}
let returnsStatus='';
function returnsPage(){
 const status=r=>{
  if(r.included_in_opening)return 'Included in opening stock';
  if(r.issue)return 'Needs review';
  if(r.outcome){
   if(r.kind==='customer'&&!Object.values(r.outcome).some(c=>c.sellable))return 'No sellable stock credited';
   return 'Stock updated';
  }
  return r.inspection?'Inspected · stock pending':'Awaiting inspection';
 };
 const rows=(business.marketplace_returns||[]).filter(r=>matches(r.order_id,r.item_id,r.awb,r.sku,r.account)&&(!returnsStatus||status(r)===returnsStatus));
 $('#content').innerHTML=`<section class="panel"><div class="section-heading"><h2>Marketplace returns</h2><div class="toolbar"><button id="import-meesho-returns" class="primary">Import Meesho delivered returns</button><button id="sync-return-inspections">Sync marketplace inspections</button></div></div>
 <div class="toolbar"><label>Status<select id="returns-status">${options(['Awaiting inspection','Inspected · stock pending','Stock updated','No sellable stock credited','Included in opening stock','Needs review'].map(name=>({id:name,name})),'name','All statuses',returnsStatus)}</select></label></div>
 ${searchBox('Search order ID, item ID, AWB, SKU or account')}${table(['Order / account','AWB / SKU','Delivered / inspection date','Units','Type','Status',''],rows.map((r,i)=>`<tr>
 <td>${r.order_id?`${esc(r.order_id)}<small>Item ID ${esc(r.item_id)}</small>`:esc(r.item_id)}<small>${esc(r.account)}</small></td><td>${esc(r.awb||'—')}<small>${esc(r.sku)}</small></td><td>${esc(r.delivered_on)}</td><td>${r.quantity}</td>
 <td>${esc({rto:'RTO',customer:'Customer return',amazon:'Amazon return',flipkart:'Flipkart return'}[r.kind])}</td><td>${status(r)}${r.marketplace==='flipkart'&&r.inspection&&!r.inspection.components?`<small>Flipkart inspection · ${r.inspection.sellable} sellable, ${r.inspection.damaged} damaged, ${r.inspection.missing} missing, ${r.inspection.wrong} wrong</small>`:''}${['meesho','amazon'].includes(r.marketplace)&&r.inspection?.state?`<small>${r.marketplace==='amazon'?'Amazon':'Meesho'} outcome · ${esc(({damaged:'Damaged',sellable:'Sellable',lost:'Lost',awaiting:'Awaiting recovery'})[r.inspection.state]||r.inspection.state)}</small>`:''}${r.inspection?.components?`<small>Component inspection saved</small>`:''}${r.issue?`<small>${esc(r.issue)}</small>`:''}</td>
 <td>${r.return_id&&r.marketplace==='meesho'?`<button data-component-return="${i}">${r.outcome?'Review / correct':'Inspect'}</button>`:!r.included_in_opening&&r.issue==='No matching warehouse dispatch'?`<button data-return-opening="${i}">Included in opening stock</button> ${stockSync.active_cutover?`<button data-return-pre-cutover="${i}">Record pre-cutover return</button>`:''}`:''}</td></tr>`).join(''))}</section>${returnsPanel()}`;
 $('#returns-status').onchange=e=>{returnsStatus=e.target.value;render();};
 $('#import-meesho-returns').onclick=meeshoReturnImport;
 $('#sync-return-inspections').onclick=async()=>{
  const button=$('#sync-return-inspections');button.disabled=true;
  try{const result=await api('/api/returns/sync',{});await refresh();notice(result.errors.length?result.errors.join(' · '):`Marketplace inspections synced: ${result.synced}.`,Boolean(result.errors.length));}
  catch(error){notice(error.message,true);}finally{button.disabled=false;}
 };
 document.querySelectorAll('[data-component-return]').forEach(button=>button.onclick=()=>componentReturnEditor(rows[Number(button.dataset.componentReturn)]));
 document.querySelectorAll('[data-return-pre-cutover]').forEach(button=>button.onclick=()=>{
  const row=rows[Number(button.dataset.returnPreCutover)];
  const listings=data.listings.filter(l=>l.account_id===row.account_id&&l.seller_sku.toLowerCase()===row.sku.toLowerCase());
  if(listings.length!==1){notice('A single mapping is required for this return SKU.',true);return;}
  componentReturnEditor({...row,components:listings[0].components},listings[0]);
 });
 document.querySelectorAll('[data-return-opening]').forEach(button=>button.onclick=()=>{
  const row=rows[Number(button.dataset.returnOpening)];
  openEditor('Include return in opening stock',`<p>Confirm that the opening count already includes the returned units that were physically present for ${esc(row.item_id)}. This closes the review without adding stock.</p>`,
   async()=>save('/api/returns/opening',{account_id:row.account_id,item_id:row.item_id}));
 });
 wireReturns();
}
function meeshoReturnImport(){
 openEditor('Import Meesho delivered returns',`<label>Meesho account<select name="account_id" required>${options(data.accounts.filter(a=>a.marketplace==='meesho'))}</select></label>
 <label>Delivered Returns CSV<input name="report_file" type="file" accept=".csv" required></label>
 <p class="small-note">Matched RTOs are restocked on the delivery date. Customer returns default to damaged. Only customer-return units marked sellable add stock.</p>`,async form=>{
  const file=form.elements.report_file.files[0];
  if(file.size>5*1024*1024)throw Error('Maximum report size is 5 MB');
  const bytes=new Uint8Array(await file.arrayBuffer());let binary='';
  for(let i=0;i<bytes.length;i+=16384)binary+=String.fromCharCode(...bytes.subarray(i,i+16384));
  await save('/api/returns/meesho/import',{account_id:form.elements.account_id.value,filename:file.name,attachment:btoa(binary)});
 });
}
function componentReturnEditor(row,listing=null){
 const conditions=['sellable','damaged','missing','wrong'];
 const amazonPreCutover=listing&&row.marketplace==='amazon';
 const inspectedCondition={sellable:'sellable',damaged:'damaged',lost:'missing'}[row.inspection?.state];
 const initialCount=(component,condition)=>{
  const product=component.product_id;
  const saved=row.outcome?.[product]?.[condition]??row.inspection?.components?.[product]?.[condition];
  const units=row.inspection?.[condition]??(inspectedCondition===condition?row.quantity:0);
  const defaultCondition={customer:'damaged',rto:'sellable'}[row.kind];
  const fallback=row.inspection?units:condition===defaultCondition?row.quantity:0;
  return saved??(listing?fallback*component.units:0);
 };
 openEditor(listing?'Record pre-cutover return':'Inspect return components',`<p>${esc(row.account)} · ${esc(row.item_id)} · ${row.quantity} returned listing units</p>
 <p>${row.kind==='customer'?'Only units marked sellable add stock. Set the condition of every component.':'Set the condition of every component from the original dispatch.'}</p>
 ${listing?`<p>Verify that this mapping matches what originally shipped and that the returned units were outside your opening count.</p><div class="fields"><label>Original dispatch date<input name="dispatch_on" type="date" value="${esc(row.inspection?.dispatched_on||'')}" ${amazonPreCutover?'':'required'}></label><label>Physical receipt date<input name="received_on" type="date" value="${row.kind==='rto'||row.kind==='customer'?esc(row.delivered_on):''}" min="${esc(stockSync.active_cutover)}" max="${esc(meta.today)}" required></label></div>${amazonPreCutover?`<label><input name="confirmed_before_cutover" type="checkbox"> I confirm this shipment left before the ${esc(stockSync.active_cutover)} cutover. I do not have the exact dispatch date.</label>`:''}`:''}
 ${row.components.map(c=>{const expected=c.units*row.quantity;return `<fieldset data-return-product="${c.product_id}"><legend>${esc(masterName(c.product_id))} · ${expected} expected</legend><div class="fields">${conditions.map(k=>`<label>${k[0].toUpperCase()+k.slice(1)}<input data-condition="${k}" type="number" min="0" max="${expected}" step="1" required value="${initialCount(c,k)}"></label>`).join('')}</div></fieldset>`;}).join('')}
 <label>Notes<input name="notes" value="${esc(row.notes||'')}"></label>`,async form=>{
  const components=[...form.querySelectorAll('[data-return-product]')].map(field=>({
   product_id:field.dataset.returnProduct,
   ...Object.fromEntries([...field.querySelectorAll('[data-condition]')].map(input=>[input.dataset.condition,input.value]))
  }));
  const fields={account_id:row.account_id,item_id:row.item_id,components,notes:form.elements.notes.value};
  if(listing)await save('/api/returns/pre-cutover',{...fields,listing_id:listing.id,dispatch_on:form.elements.dispatch_on.value,received_on:form.elements.received_on.value,...(form.elements.confirmed_before_cutover?.checked?{confirmed_before_cutover:true}:{})});
  else await save('/api/returns/inspect',fields);
 });
}
function returnsPanel(){
 return `<section class="panel"><div class="section-heading"><h2>Physical returns & inspection</h2><button id="receive-order-return">+ Receive order return</button></div><p class="small-note">Use listing units, not bundle component units. Missing units never add stock and are not deducted a second time. A complete bundle must be inspected as a listing unit; handle incomplete bundles with a reasoned product-level stock adjustment.</p>${table(['Order','Expected / physically received','Receipt date','Inspection',''],(business.returns||[]).filter(r=>!(business.marketplace_returns||[]).some(x=>x.return_id===r.id)).map(r=>`<tr><td>${esc(r.reference)}</td><td>${r.quantity} / ${r.received}</td><td>${esc(r.occurred_on)}</td><td>${r.inspected?`Sellable ${r.sellable}, damaged ${r.damaged}, missing ${r.missing}, wrong ${r.wrong}`:'Awaiting inspection'}</td><td>${r.inspected?'':`<button data-inspect-return="${r.id}">Inspect</button>`}</td></tr>`).join(''))}</section>`;
}
function wireReturns(){
 $('#receive-order-return').onclick=()=>bizEditor('Receive physical order return','return_receive',`<label>Dispatched order<select name="reservation_id" required>${options(business.reservations.filter(r=>r.state==='dispatched'&&!(business.returns||[]).some(x=>x.reservation_id===r.id)).map(r=>({...r,name:r.reference+' · '+r.quantity+' listing units'})))}</select></label><label>Actually received listing units<input name="received" type="number" min="0" step="1" value="0" required></label><label>Notes / evidence reference<input name="notes"></label><p class="small-note">Received stock is held for inspection. Enter zero for a fully missing shipment only after confirming the shortage.</p>`);
 document.querySelectorAll('[data-inspect-return]').forEach(button=>button.onclick=()=>{const r=business.returns.find(r=>r.id===button.dataset.inspectReturn);bizEditor('Inspect returned goods','return_inspect',`<p>${esc(r.reference)} · expected ${r.quantity}, received ${r.received}. Explain every dispatched unit.</p><div class="fields">${['sellable','damaged','missing','wrong'].map(k=>`<label>${esc(k)} listing units<input name="${k}" type="number" min="0" step="1" value="${k==='missing'?r.quantity-r.received:0}" required></label>`).join('')}</div><label>Inspection notes / claim reference<input name="notes"></label>`,{return_id:r.id});});
}
function marketplaceEditor(){
 let reviewed=null,loadVersion=0,loadingReview=false;
 const start=stockSync.start_on||meta.today;
 openEditor('Marketplace stock sync details',`<label>Stock start date<input id="sync-since" type="date" max="${meta.today}" value="${esc(start)}" required></label><p class="small-note">Stock processing runs when imports are saved; you do not need to save here after uploading reports. This view shows recorded movements and allows selected manual corrections. Orders before the start date are excluded.</p><button id="load-sync" type="button">Refresh order details</button><p id="sync-help" role="status">Loading order details…</p><div id="sync-results"></div>`,async form=>{
  if(loadingReview||!reviewed||$('#sync-since').value!==reviewed.since)return;
  const items=[...form.querySelectorAll('[data-sync-row]')].filter(row=>row.querySelector('input[type=checkbox]').checked).map(row=>({key:row.dataset.syncRow,occurred_on:row.querySelector('input[type=date]').value}));
  if(!items.length){updateSelection();return;}
  if(items.some(i=>!i.occurred_on)){updateSelection();return;}
  const result=await api('/api/marketplace/apply',{since:reviewed.since,items});
  const failures=result.results.filter(r=>r.error);
  await refresh();
  if(failures.length){await load();throw Error(`${result.saved} processed. ${failures.map(r=>r.key+': '+r.error).join('; ')}`);}
  $('#dialog').close();notice(`${result.saved} marketplace orders processed. Automatic tracking continues in the background.`);
 });
 const dateInput=$('#sync-since');
 $('#save').textContent='Post selected movements';$('#save').disabled=true;
 const updateSelection=()=>{
  if($('#sync-since')!==dateInput)return;
  const selected=[...$('#editor').querySelectorAll('[data-sync-row]')].filter(row=>row.querySelector('input[type=checkbox]').checked);
  const missing=selected.some(row=>!row.querySelector('input[type=date]').value);
  $('#save').disabled=loadingReview||!reviewed||$('#sync-since').value!==reviewed.since||!selected.length||missing;
  $('#sync-help').textContent=loadingReview?'Loading order details…':missing?'Enter an actual movement date for each selected order.':selected.length?`${selected.length} selected for manual posting.`:'Already tracked orders need no action. Select an unprocessed order only if a manual movement is needed.';
 };
 const load=async()=>{
  const version=++loadVersion,since=$('#sync-since').value;reviewed=null;loadingReview=true;$('#save').disabled=true;$('#form-error').hidden=true;$('#sync-results').innerHTML='';updateSelection();
  try{
   if(!since)throw Error('Choose a stock start date');
   const next=await api('/api/marketplace/preview?since='+encodeURIComponent(since));
   if(version!==loadVersion||$('#sync-since')!==dateInput||dateInput.value!==since)return;
   reviewed=next;
   const labels={market_dispatch:'Dispatch',reserve:'Reserve',release:'Release',done:'Already handled',review:'Needs attention'};
   $('#sync-results').innerHTML=reviewed.errors.map(e=>`<p class="error">${esc(e)}</p>`).join('')+table(['Select','Account / order','SKU / units','Marketplace status','Recorded stock state','Proposed action','Actual movement date / review'],reviewed.rows.map(r=>`<tr data-sync-row="${esc(r.key)}"><td><input type="checkbox" aria-label="Select ${esc(r.item)}" ${r.issues.length||['done','review'].includes(r.action)?'disabled':''}></td><td>${esc(r.platform)} · ${esc(r.account_name)}<small>${esc(r.item)}</small></td><td>${esc(r.sku)}<small>${r.quantity} units</small></td><td>${esc(r.status)}</td><td>${esc(r.stock_state||'not tracked')}<small>${esc(r.stock_date||'')}</small></td><td>${esc(labels[r.action]||r.action)}</td><td><input type="date" min="${reviewed.since}" max="${meta.today}" value="${esc(r.effective_on)}" aria-label="Actual movement date for ${esc(r.item)}" ${['done','review'].includes(r.action)?'disabled':''}>${r.issues.map(i=>`<small class="error">${esc(i)}</small>`).join('')}${!r.effective_on&&!['done','review'].includes(r.action)?'<small>Enter the actual date for manual posting.</small>':''}</td></tr>`).join(''));
   $('#sync-results').onchange=updateSelection;
  }catch(e){if(version===loadVersion&&$('#sync-since')===dateInput){$('#form-error').hidden=false;$('#form-error').textContent=e.message;}}
  finally{if(version===loadVersion&&$('#sync-since')===dateInput){loadingReview=false;updateSelection();}}
 };
 validateEditorSave=updateSelection;$('#load-sync').onclick=load;dateInput.onchange=load;
 return load();
}
