const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert');
const elements=new Map();
const document={createElement(){return {};},querySelector(s){if(!elements.has(s))elements.set(s,{value:'',hidden:false,innerHTML:'',textContent:'',classList:{toggle(){}},addEventListener(){},focus(){},setSelectionRange(){},after(node){this.afterNode=node;}});return elements.get(s);},querySelectorAll(){return []}};
const ctx=vm.createContext({document,console});
vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/app.js'),'utf8').replace(/initialize\(\);\s*$/,''),ctx);
vm.runInContext(`data={totals:{products:1,sellable:10,damaged:2,low_stock:0},products:[{id:1,sku:'<script>',name:'Set',unit:'set',sellable:10,damaged:2,reorder_level:2,low_stock:false,notes:''}],accounts:[{id:'flipkart-main',name:'Flipkart Main'}],listings:[{id:1,account_id:'flipkart-main',account_name:'Flipkart Main',seller_sku:'PACK2',can_fulfil:5,components:[{product_id:1,units:2,sku:'<script>'}]}],documents:[]};stockPage();`,ctx);
let html=elements.get('#content').innerHTML;
assert(html.includes('&lt;script&gt;'));assert(!html.includes('<script>'));
assert(html.includes('Sellable on hand'));assert(html.includes('<th>Reserved</th>'));assert(html.includes('<th>Available</th>'));
vm.runInContext('mappingsPage()',ctx);html=elements.get('#content').innerHTML;
assert(html.includes('2 × &lt;script&gt;'));assert(html.includes('PACK2'));assert(html.includes('Can fulfil'));
assert(!html.includes('Supplier payments'),'Keep later features out of the inventory flow');
vm.runInContext('productsPage()',ctx);html=elements.get('#content').innerHTML;assert(html.includes('Add product'));
vm.runInContext("data.documents=[{id:'doc1',occurred_on:'2026-11-22',kind:'opening',reference:'COUNT1',notes:'Physical count',scope:'warehouse',lines:[{sku:'A',bucket:'sellable',quantity:10}]}];ledgerPage()",ctx);
assert(elements.get('#content').innerHTML.includes('Reverse'));
vm.runInContext("candidates.rows=[{account_id:'flipkart-main',seller_sku:'PACK2',title:'Already mapped'},{account_id:'flipkart-main',seller_sku:'Brush-20',title:'Black brush set'},{account_id:'amazon-main',seller_sku:'Brush-20',title:'Amazon brush set'},{account_id:'flipkart-main',seller_sku:'Brush-20',title:'Duplicate source'},{account_id:'flipkart-main',seller_sku:'B30',title:'Brown brush set'}]",ctx);
assert.equal(vm.runInContext("skuSuggestions('flipkart-main','BRUSH').length",ctx),2,'Search SKU/title without case sensitivity and deduplicate');
assert.equal(vm.runInContext("skuSuggestions('flipkart-main','black')[0].seller_sku",ctx),'Brush-20');
assert.equal(vm.runInContext("skuSuggestions('flipkart-main','PACK2').length",ctx),0,'Exclude existing mappings');
assert.equal(vm.runInContext("skuSuggestions('amazon-main','brush').length",ctx),1,'Filter by selling account');
assert.equal(vm.runInContext("skuSuggestions('flipkart-main','  b30  ')[0].seller_sku",ctx),'B30');
vm.runInContext("candidates.rows=Array.from({length:40},(_,i)=>({account_id:'flipkart-main',seller_sku:'SKU'+i,title:'Item'}))",ctx);
assert.equal(vm.runInContext("skuSuggestions('flipkart-main','').length",ctx),20,'Limit dropdown length');
console.log('Inventory UI checks passed: escaping, shared-stock labels, bundles, ledger and honest backup status.');
vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/business.js'),'utf8'),ctx);
vm.runInContext(`business={as_of:'2026-11-23',bills:[{id:'b',supplier:'<script>',invoice:'INV1',occurred_on:'2026-11-01',due_on:'2026-11-30',total:1000000,paid:600000,credit:0,outstanding:400000,confirmed:true}],suppliers:[{id:'s',name:'<script>',notes:'<img>',phone:'',balance:400000,unallocated:0,billed:1000000,paid:600000}],cash_accounts:[],expenses:[],events:[],reservations:[],returns:[],totals:{supplier_due:400000,supplier_advance:0,cash:0,expense_due:0,expenses:0},valuation:{complete:false,known_value:800000,products:[{id:1,sku:'<script>',name:'Set',quantity:80,complete:false,known_value:800000,value:null,average_cost:null}]}};purchasesPage()`,ctx);
html=elements.get('#content').innerHTML;assert(html.includes('&lt;script&gt;'));assert(!html.includes('<script>'));assert(html.includes('4,000.00'));assert(html.includes('6,000.00'));
assert(html.includes('data-edit-bill="b"'));assert(html.includes('data-edit-supplier="s"'));
assert(html.includes('Purchase without invoice'));
assert(html.includes('Opening supplier balance'));
vm.runInContext('reportsPage()',ctx);html=elements.get('#content').innerHTML;assert(!html.includes('Incomplete valuation'));assert(html.includes('Consolidated sales profit is not calculated'));
vm.runInContext("page='costs';businessPage()",ctx);html=elements.get('#content').innerHTML;assert(html.includes('Incomplete valuation'));assert(html.includes('Cost missing'));assert(html.includes('Average unit cost'));
assert(vm.runInContext('stockLine(1)',ctx).includes('value="1" selected'));
vm.runInContext("business.valuation.products[0].missing_cost_sources=[{document_id:'doc1',missing_quantity:1}];costsPage()",ctx);
assert(elements.get('#content').innerHTML.includes('data-update-cost="1"'));
vm.runInContext("business.events=[{id:'evt',kind:'supplier_payment',reference:'<script>',occurred_on:'2026-01-01',payload:{amount:100,notes:'<img>'},voided:true}];financePage()",ctx);
html=elements.get('#money-history-rows').innerHTML;assert(html.includes('Reversed'));assert(!html.includes('data-void-event="evt"'));assert(!html.includes('<script>'));assert(html.includes('&lt;img&gt;'));
vm.runInContext(`business.cash_accounts=[{id:'cash',name:'Cash drawer'},{id:'bank',name:'Bank'}];
business.suppliers=[{id:'ptc',name:'PTC'}];
business.bills=[{id:'bill',invoice:'INV-100'}];
business.events=[
 {id:'pay',kind:'supplier_payment',reference:'UPI-42',occurred_on:'2026-01-10',
  payload:{amount:10000,account_id:'bank',supplier_id:'ptc',payment_method:'UPI',notes:'Supplier deposit',
           allocations:[{bill_id:'bill',amount:8500}]}},
 {id:'transfer',kind:'transfer',reference:'TRF-1',occurred_on:'2026-01-11',
  payload:{amount:10000,account_id:'cash',to_account_id:'bank'}}
];financePage();`,ctx);
assert(elements.get('#money-history-rows').innerHTML.includes('Cash drawer → Bank'));
elements.get('#money-query').value='inv-100';elements.get('#money-query').oninput();
assert(elements.get('#money-history-rows').innerHTML.includes('UPI-42'));
assert(!elements.get('#money-history-rows').innerHTML.includes('TRF-1'));
elements.get('#money-query').value='';elements.get('#money-query').oninput();
elements.get('#money-account').value='bank';elements.get('#money-account').onchange();
assert(elements.get('#money-history-rows').innerHTML.includes('TRF-1'));
elements.get('#money-from').value='2026-01-11';elements.get('#money-from').onchange();
assert(!elements.get('#money-history-rows').innerHTML.includes('UPI-42'));
vm.runInContext("openEditor=(title,fields)=>$('#editor-fields').innerHTML=fields;moneyHistoryDetail(moneyHistoryEntries()[0])",ctx);
html=elements.get('#editor-fields').innerHTML;assert(html.includes('Payment method'));assert(html.includes('INV-100'));assert(html.includes('Supplier deposit'));
console.log('Purchases and finance UI checks passed: escaped records, separate paid/due balances, reversed records and incomplete-cost disclosure.');
vm.runInContext("stockSync={enabled:true,start_on:'2026-11-23',last_run:{checked_at:'2026-11-23',changed:2,unmapped:0,exceptions:[{key:'<script>',sku:'A',account:'Main',reason:'Short stock'}]}}",ctx);
html=vm.runInContext('trackingPanel()',ctx);assert(html.includes('when a marketplace import is saved')); assert(html.includes('1 stock exceptions'));assert(html.includes('&lt;script&gt;'));assert(!html.includes('<script>'));
vm.runInContext('showTrackingAlert()',ctx);assert(elements.get('#stock-sync-alert').textContent.includes('1 exceptions'));
