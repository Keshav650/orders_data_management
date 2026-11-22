const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert');
const elements=new Map(),document={querySelector(s){if(!elements.has(s))elements.set(s,{textContent:'',innerHTML:'',hidden:false,disabled:false});return elements.get(s);},querySelectorAll(){return []}};
const ctx=vm.createContext({document,console});vm.runInContext(fs.readFileSync(path.join(__dirname,'../workspace_static/app.js'),'utf8').replace(/initialize\(\);\s*$/,''),ctx);
ctx.state={data_root:'Local data',backup_root:'OneDrive backups',services:[{id:'amazon',name:'Amazon',letter:'a',port:8775,url:'http://127.0.0.1:8775',state:'running',message:'Ready',description:'Orders',accounts:2},{id:'flipkart',name:'Flipkart',letter:'f',port:8770,url:'http://127.0.0.1:8770',state:'stopped',message:'Not running',description:'<script>'}]};
vm.runInContext('cards(state)',ctx);const html=elements.get('#apps').innerHTML;
assert(html.includes('Open Amazon'));assert(html.includes('http://127.0.0.1:8775'));assert(html.includes('2 selling accounts'));
assert(html.includes('data-start="flipkart"'));assert(html.includes('aria-disabled="true"'));assert(html.includes('&lt;script&gt;'));assert(!html.includes('<script>'));
assert.equal(elements.get('#summary').textContent,'1 of 2 apps running');assert.equal(elements.get('#data-path').textContent,'Local data');
console.log('Workspace home checks passed: app links, live status, account count, stopped-state controls and escaping.');
