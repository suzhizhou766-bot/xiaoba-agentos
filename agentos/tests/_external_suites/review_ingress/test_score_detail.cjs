'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const path = require('node:path');
const fs = require('node:fs');
const page = path.basename(__dirname)==='review_ingress'
  ? '../../../src/xiaoba_review/page.js' : '../xiaoba_review/page.js';
const src = fs.readFileSync(path.join(__dirname,page),'utf8');
const block = src.slice(src.indexOf('const labels ='),src.indexOf('function note('))+
              src.slice(src.indexOf('function render(state)'),src.indexOf('async function refresh()'));

function render(state){
  const actions=[], elements={}, text=[];
  function createElement(tag){
    const el={tag,append(){},replaceChildren(){},scrollIntoView(){}};
    Object.defineProperty(el,'textContent',{set:s=>text.push(s)});
    return el;
  }
  const ctx=vm.createContext({document:{createElement}, $:id=>elements[id]??=createElement('div'),
    requestedId:'req',scrolledToRequest:false,selectSources(){},action:(parent,label)=>actions.push(label)});
  vm.runInContext(block,ctx);
  ctx.render({sources:[],requests:[{
    state, id:'req', candidate_id:'subject', revision:1, deliveries:[],history:[],
    assignments:[{id:'seat',active:true,role:'peer',
      card:{reviewer_id:'reviewer',source_ref:'test',channel:'backend_adapter'}}],
    receipts:[{assignment_id:'seat',status:'identity_pending',data:{reviewer_id:'reviewer',verdict:'PASS'}}]
  }],decision_packets:[]});
  return {actions,text:text.join(' ')};
}

test('an invalid or temporarily unreadable request exposes history only',()=>{
  for(const state of ['stale','value_discarded','binding_unavailable','invalidated']){
    const {actions,text}=render(state);
    assert.deepEqual(actions,[]);
    assert.doesNotMatch(text,/打开原卡人工裁决/);
    assert.match(text,/完整时间线/);
    assert.match(text,/原始回执/);
  }
});
test('an active request keeps its existing actions',()=>{
  const {actions,text}=render('waiting_receipts');
  assert.ok(actions.includes('调用已登记后台'));
  assert.ok(actions.includes('更换审查节点 2'));
  assert.ok(actions.includes('核对实际来源与交接依据'));
  assert.match(text,/打开原卡人工裁决/);
});
