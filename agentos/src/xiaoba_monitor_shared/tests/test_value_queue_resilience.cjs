'use strict';
const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const src = fs.readFileSync(path.join(__dirname, '../monitor-review-center.js'), 'utf8');
const fixture = fs.readFileSync(path.join(__dirname, 'test_v1625_value_queue_ui.cjs'), 'utf8');
const dom = vm.createContext({});
vm.runInContext(fixture.slice(fixture.indexOf('function makeEl('), fixture.indexOf('// Extract refreshValueQueue')), dom);
const script = src.slice(src.indexOf('let valueQueueBusy=false;'),src.indexOf('/* ---- 单条任务交付确认'));
const response = body => ({ok:true, status:200, json:async()=>body});
const row = (task_id='a', status='not_started') => ({
  task_id, candidate_sha256:'a'.repeat(64), queue_status:'awaiting_value_review',
  dispatch:{status}, allowed_actions:['dispatch']
});
const list = (...items) => response({ok:true,items});
function defer(){
  let resolve, reject;
  const promise = new Promise((yes,no)=>{resolve=yes; reject=no;});
  return {promise,resolve,reject};
}
function page(){
  const els={}, $=id=>els[id]??=dom.makeEl();
  const reads=[], writes=[], posts=[], timers=new Map(), signals=[];
  const ctx=vm.createContext({
    $, document:{createElement:dom.makeEl}, TOKEN:'synthetic', refresh:()=>{}, AbortController,
    setTimeout:(fn,ms)=>{timers.set(fn,ms); return fn;},
    clearTimeout:id=>timers.delete(id),
    fetch:async(url,options)=>{
      if(options.method==='POST'){
        posts.push(JSON.parse(options.body));
        assert.ok(writes.length);
        return writes.shift();
      }
      signals.push(options.signal);
      assert.ok(reads.length);
      return reads.shift();
    }
  });
  vm.runInContext(script,ctx);
  return {
    reads, writes, posts, timers, signals,
    read:r=>{reads.push(r); return ctx.refreshValueQueue();},
    poll:()=>ctx.refreshValueQueue(),
    buttons:()=>dom.findByTag($('valueReviewRows'),'button'),
    rows:()=>$('valueReviewRows').children,
    summary:()=>$('valueReviewSummary').textContent,
    message:()=>$('valueReviewMessage').textContent
  };
}

test('invalid responses keep the last entry read-only, a valid empty array is empty', async()=>{
  const p=page();
  await p.read(list(row()));
  const old=p.buttons()[0];
  for(const value of [null,{}, {ok:true,items:null}, {ok:true,items:[{}]},
                      {ok:true,items:[{...row(),allowed_actions:null}]},
                      {ok:true,items:[{...row(),candidate_sha256:'bad'}]}]){
    await p.read(response(value));
    assert.match(p.summary(),/未知/);
    assert.equal(p.rows().length,1);
    assert.ok(old.disabled);
    await old.listeners.click();
    assert.equal(p.posts.length,0);
  }
  await p.read(list());
  assert.match(p.summary(),/^0 条/);
  assert.equal(p.timers.size,0);
});

test('offline leaves no usable old button, including detached click callbacks after recovery',async()=>{
  const p=page();
  await p.read(list(row()));
  const old=p.buttons()[0];
  await p.read(Promise.reject(new Error('offline')));
  assert.equal(old.disabled,true);
  assert.match(p.message(),/旧列表/);
  await p.read(list(row()));
  old.disabled=false;
  await old.listeners.click();
  assert.equal(p.posts.length,0);
  assert.equal(p.buttons()[0].disabled,false);
});

for(const phase of ['headers','json']){
  test('timeout during '+phase+' releases the reader and late data cannot replace recovered rows',async()=>{
    const p=page(), late=defer();
    const pending=p.read(phase==='headers'?late.promise:{ok:true,json:()=>late.promise});
    await new Promise(resolve=>setImmediate(resolve));
    await p.poll();
    assert.equal(p.signals.length,1);
    assert.equal(p.timers.size,1);
    const [[expire,ms]]=[...p.timers];
    assert.equal(ms,25000);
    expire();
    await pending;
    assert.equal(p.signals[0].aborted,true);
    assert.match(p.message(),/超时/);
    assert.equal(p.timers.size,0);
    await p.read(list(row('recovered')));
    late.resolve(phase==='headers'?list():{ok:true,items:[]});
    await new Promise(resolve=>setImmediate(resolve));
    assert.match(p.summary(),/^1 条/);
    assert.match(dom.collectText(p.rows()[0]),/recovered/);
  });
}

test('redraw and tab refresh cannot resubmit, another task remains available',async()=>{
  const p=page(), first=defer();
  await p.read(list(row(),row('b')));
  p.writes.push(first.promise);
  const post=p.buttons()[0].listeners.click();
  for(const entry of [row('a','started'), {...row(),in_progress:true,allowed_actions:[]}]){
    await p.read(list(entry,row('b')));
    assert.deepEqual([...p.buttons()].map(b=>b.disabled),[true,false]);
    await p.buttons()[0].listeners.click();
  }
  assert.equal(p.posts.length,1);
  p.reads.push(list(row('b')));
  first.resolve(response({ok:true,result:{route:'completed'}}));
  await post;
  assert.equal(p.buttons().length,1);
  assert.equal(p.buttons()[0].disabled,false);
  assert.equal(p.posts.length,1);
});

test('a read predating POST completion is discarded and followed by a fresh read',async()=>{
  const p=page(), post=defer(), late=defer();
  await p.read(list(row()));
  p.writes.push(post.promise);
  const click=p.buttons()[0].listeners.click();
  const poll=p.read(late.promise);
  post.resolve(response({ok:true,result:{route:'completed'}}));
  await click;
  p.reads.push(list());
  late.resolve(list(row()));
  await poll;
  assert.equal(p.signals.length,3);
  assert.match(p.summary(),/^0 条/);
  assert.equal(p.buttons().length,0);
  assert.equal(p.posts.length,1);
});

test('lost write response never triggers an automatic resubmission',async()=>{
  const p=page();
  await p.read(list(row()));
  p.writes.push(Promise.reject(new Error('offline')));
  p.reads.push(list({...row(),in_progress:true,allowed_actions:[]}));
  await p.buttons()[0].listeners.click();
  assert.match(p.message(),/未能确认/);
  assert.equal(p.buttons()[0].disabled,true);
  await p.read(list());
  assert.equal(p.posts.length,1);
});

test('permanent invalidation has a review link, a temporary shortage retains retry',async()=>{
  const p=page();
  const stale={...row('old'),allowed_actions:[],dispatch:{status:'blocked',
    block_code:'binding_invalidated',request_id:'old/1'}};
  await p.read(list(stale,row('shortage','blocked'),
    {queue_status:'blocked_event',dispatch:{status:'blocked'},allowed_actions:[]}));
  const [denied,retry,diagnostic]=p.rows();
  assert.match(dom.collectText(denied),/原请求已失效/);
  assert.doesNotMatch(dom.collectText(denied),/等待审查节点|重试评分/);
  assert.equal(dom.findByTag(denied,'a')[0].href,'/open-review?request=old%2F1');
  assert.match(dom.collectText(retry),/重试评分/);
  assert.match(dom.collectText(diagnostic),/人工核对/);
  assert.equal(p.buttons().length,1);
});
