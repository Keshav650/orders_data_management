const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert');
const elements=new Map();
const document={querySelector(s){if(!elements.has(s))elements.set(s,{value:'',hidden:false,innerHTML:'',textContent:'',dataset:{},classList:{toggle(){}},addEventListener(){},focus(){},setSelectionRange(){}});return elements.get(s);},querySelectorAll(){return []}};
const context=vm.createContext({document,URLSearchParams,Intl,console});
vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/app.js'),'utf8').replace(/initialize\(\);\s*$/,''),context);
vm.runInContext(`
data={as_of:'2026-11-22',orders:Array.from({length:60},(_,i)=>({
 item_id:String(i),order_id:'OD'+i,sku:i===0?'<script>':'A',quantity:2,
 ordered_on:'2026-11-01',status:'DELIVERED',net:120000000,purchase_total:40000000,
 packaging:5000000,profit:i===0?null:75000000,provisional:75000000,
 payment_count:i<2?0:1,excluded:i===1,returned:i===0,state:i===0?'Unpaid':i===2?'Review':'Recognized',
 issues:i===0?['Return inspection incomplete']:[],return_category:i===0?'RTO':'',
 inspection:{sellable:1,damaged:0,missing:0,wrong:0,claim_status:'Pending',claim_reference:''},awaiting_inspection_units:1
})),sku_totals:[]};
page='awaiting';`,context);
assert.equal(vm.runInContext('matchingRows().length',context),1,'Exclude unpaid cancellations');
vm.runInContext("page='returns'",context);
assert.equal(vm.runInContext('matchingRows().length',context),1,'Single consolidated return queue');
vm.runInContext("ordersPage()",context);
let html=elements.get('#content').innerHTML;
assert(html.includes('1 pending'));
assert(html.includes('&lt;script&gt;'),'Escape imported SKU text');
assert(!html.includes('<script>'),'Never render imported markup');
vm.runInContext("page='orders';ordersPage()",context);
html=elements.get('#content').innerHTML;
assert.equal((html.match(/data-order=/g)||[]).length,50,'Paginate long order lists');
assert(html.includes('Page 1 of 2'));
assert(!html.includes('Flipkart share'),'Keep offer breakdown out of main order table');
vm.runInContext("pageNumber=2;ordersPage()",context);
assert.equal((elements.get('#content').innerHTML.match(/data-order=/g)||[]).length,10);
vm.runInContext("state='Review';pageNumber=1;ordersPage()",context);
assert.equal((elements.get('#content').innerHTML.match(/data-order=/g)||[]).length,1);
assert.equal(vm.runInContext("stateLabel('Recognized')",context),'Profit checked','Do not claim final settlement');
vm.runInContext("state='All';search='OD59'",context);
assert.equal(vm.runInContext('matchingRows()[0].item_id',context),'59');
vm.runInContext(`meta={today:'2026-11-22'};single={...data.orders[0],quantity:1,inspection:{sellable:0,damaged:1,missing:0,wrong:0,claim_status:'Pending',claim_reference:'C123',evidence:'photo.jpg',notes:'Damaged box'}};`,context);
html=vm.runInContext('inspectionFields(single)',context);
assert(html.includes('name="unit_outcome"'),'Single unit uses one outcome selector');
assert(!html.includes('type="number"'),'Avoid four quantity controls for a single unit');
assert.equal((html.match(/type="hidden"/g)||[]).length,4,'Keep the backend quantity contract');
assert(html.includes('value="damaged" selected'));
assert(html.includes('value="C123"')&&html.includes('value="photo.jpg"')&&html.includes('Damaged box'),'Retain evidence and claims');
assert(html.includes('class="claim-fields" open'),'Open existing claim information');
assert.equal((vm.runInContext('inspectionFields(data.orders[0])',context).match(/type="number"/g)||[]).length,4,'Multi-unit returns retain quantity controls');
const controls={unit_outcome:{value:'missing'},sellable_units:{value:1},damaged_units:{value:0},missing_units:{value:0},wrong_units:{value:0}};
context.inspectionForm={querySelector(){return controls.unit_outcome;},elements:controls};
vm.runInContext('wireInspection(inspectionForm)',context);
assert.equal(controls.sellable_units.value,'0');assert.equal(controls.missing_units.value,'1');
controls.unit_outcome.value='pending';controls.unit_outcome.onchange();
assert(['sellable','damaged','missing','wrong'].every(k=>controls[k+'_units'].value==='0'),'Pending must not imply sellable');
assert(vm.runInContext("returnProgress({...single,issues:['Return refund appears incomplete']})",context).includes('Return refund appears incomplete'),'Retain financial blockers in compact status');
vm.runInContext("catalog=[{sku:'A',title:'First',orders:1,history:[],policy:'non_returnable'},{sku:'B',title:'Second',orders:1,history:[],policy:'non_returnable'}];productsPage()",context);
html=elements.get('#content').innerHTML;
assert.equal((html.match(/id="update-costs"/g)||[]).length,1,'One update button for all SKUs');
assert(!html.includes('Save product'),'Remove per-SKU save buttons');
assert.equal(vm.runInContext("kindLabel('returns')",context),'Returns report');
context.previewChecks={return_checks:[{return_id:'R1',item_id:'100',issues:['Order report missing']}]};
assert(vm.runInContext('returnImportChecks(previewChecks)',context).includes('Order report missing'));
vm.runInContext("data.return_report_exceptions=[{return_id:'R1',item_id:'999',sku:'A',quantity:1,issues:['Order report missing']}];",context);
assert(vm.runInContext('returnExceptions()',context).includes('999'),'Unmatched returns stay visible');
vm.runInContext("receivedDefault={...single,assumed_sellable_units:1,inspection:{...single.inspection,damaged:0},awaiting_inspection_units:1};",context);
assert(vm.runInContext('inspectionFields(receivedDefault)',context).includes('Resellable (default)'));
assert(vm.runInContext('returnProgress(receivedDefault)',context).includes('resellable by default'));
console.log('Workspace checks passed: unpaid exclusions, returns, review filtering, pagination, search and escaping.');
