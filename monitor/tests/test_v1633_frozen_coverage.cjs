'use strict';

// Run the actual read-only frozen renderer and stage badge with synthetic route replies.
// No browser, real tasks, network, or local user data are used.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '..', 'monitor-review-center.js'), 'utf8');
function sourceBlock(start, end) {
  const left = script.indexOf(start), right = script.indexOf(end, left + start.length);
  assert.ok(left >= 0 && right > left, 'expected monitor source block');
  return script.slice(left, right);
}
const frozenSource = sourceBlock('  let frozen=null,', '  function fzPhase(');
const navActions = sourceBlock('  $("rcFrozenFirst")?.addEventListener(', '  $("rcFrozenList").addEventListener(');
const dialogSource = sourceBlock('  function fzPhase(', '  $("rcFrozenFirst")?.addEventListener(')
  + sourceBlock('  $("rcFrozenList").addEventListener(', '  $("fzGo").addEventListener(');
const keptSource = sourceBlock('  async function loadKept(', '  $("rcKeptList").addEventListener(');
const badgeSource = sourceBlock('  function stageBadgeCount(', '  function steps(');
const response = (items, complete) => ({ok: true, items, count: items.length, complete});
const oldTask = {
  id: 'fixture-boundary', title: '合成冻结任务', freezeHash: 'a'.repeat(64),
  failures: [], succeeded: [], frozenAt: 0,
};

async function drain() {
  for (let i=0; i<8; i++) await Promise.resolve();
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve=ok; reject=fail; });
  return {promise, resolve, reject};
}

function monitor(frozenReply, pending = [], retained = []) {
  const elements = new Map(), calls = [];
  const document = {hidden: false, body: {}};
  document.activeElement = document.body;
  let now = 2_000_000;
  class Clock extends Date { static now() { return now; } }
  const $ = id => {
    if (!elements.has(id)) elements.set(id, {focused: 0, events: {}, focus() {
      this.focused++;
      document.activeElement = this;
    },
      addEventListener(name, handler) { this.events[name] = handler; },
      async click() {
        if (this.disabled) return;
        this.focus();
        this.events.click({currentTarget: this});
        // Native dispatch does not await async listeners.
        await drain();
      },
    });
    return elements.get(id);
  };
  const replies = {frozen: frozenReply, state: {items: pending}, retained: {items: retained}};
  let deadline;
  const context = vm.createContext({
    AbortSignal: {timeout(ms) { deadline = new AbortController(); deadline.ms = ms; return deadline.signal; }},
    $, TOKEN: 'synthetic-token', document, Date: Clock, esc: String, when: String,
    async api(route, body, signal) {
      if (signal && replies[route] === 'hang') {
        return new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(new Error('timeout'))));
      }
      calls.push(route);
      if (replies[route] instanceof Error) throw replies[route];
      return replies[route];
    },
  });
  vm.runInContext('let state=null,kept=null,keptBusy=false,keptAt=0,keptAsk=null; function renderKept(){}\n'
    + keptSource + frozenSource + badgeSource + navActions + dialogSource +
    '\nObject.assign(globalThis,{renderFrozen,loadFrozen,refreshBadge,loadKept});', context);
  return {
    $, calls, document,
    refreshBadge: () => context.refreshBadge(),
    timeout() { assert.equal(deadline.ms, 25000); deadline.abort(); },
    render: () => context.renderFrozen(),
    poll() { now+=30_001; return context.loadFrozen(); },
    refresh: () => context.loadFrozen(true),
    readKept: () => context.loadKept(true),
    async read() { await context.loadFrozen(true); await context.refreshBadge(); },
    setFrozen(reply, route = "frozen") { replies[route] = reply; },
  };
}

test('第 1000 条仍列得到，显示准确数量和原恢复入口', async () => {
  const h = monitor(response([oldTask], true));
  await h.read();
  assert.equal(h.$('rcFrozenCount').textContent, '1');
  assert.equal(h.$('rcFrozenWarn').hidden, true);
  assert.match(h.$('rcFrozenList').innerHTML, /合成冻结任务/);
  assert.match(h.$('rcFrozenList').innerHTML, /data-fz="0"/);
  assert.equal(h.$('tabBadge').textContent, 1);
  assert.equal(h.$('tabBadge').hidden, false);
  assert.deepEqual(h.calls, ['frozen', 'state', 'retained', 'frozen']);
});

test('第 1001 条超出覆盖面，成功返回空列表也不能显示零或无待办', async () => {
  const h = monitor(response([], false));
  await h.read();
  assert.equal(h.$('rcFrozenCount').textContent, '—');
  assert.equal(h.$('rcFrozenWarn').hidden, false);
  assert.match(h.$('rcFrozenWarn').textContent, /较早的冻结任务可能未列出/);
  assert.match(h.$('rcFrozenList').innerHTML, /无法确认总数/);
  assert.doesNotMatch(h.$('rcFrozenList').innerHTML, /现在没有冻结任务/);
  assert.equal(h.$('tabBadge').textContent, '…');
  assert.equal(h.$('tabBadge').hidden, false);
});

test('部分清单仍可操作已显示条目，独立队列总数只能当下限', async () => {
  const h = monitor(response([oldTask], false), [1, 2], [3]);
  await h.read();
  assert.equal(h.$('rcFrozenCount').textContent, '1+');
  assert.match(h.$('rcFrozenList').innerHTML, /data-fz="0"/);
  assert.equal(h.$('tabBadge').textContent, '4+');
  assert.match(h.$('tabBadge').title, /总数未确认/);
});

test('未加载不是零，只有确认完整的空列表才表示没有冻结任务', async () => {
  const h = monitor(response([], true));
  h.render();
  assert.equal(h.$('rcFrozenCount').textContent, '—');
  assert.match(h.$('rcFrozenList').innerHTML, /正在读取/);
  await h.read();
  assert.equal(h.$('rcFrozenCount').textContent, '0');
  assert.match(h.$('rcFrozenList').innerHTML, /现在没有冻结任务/);
  assert.equal(h.$('rcFrozenWarn').hidden, true);
  assert.equal(h.$('tabBadge').hidden, true);
  assert.equal(h.$('tabBadge').title, '');
});

test('刷新故障不复用刚才的零，恢复后清除不完整提示', async () => {
  const h = monitor(response([], true));
  await h.read();
  h.setFrozen(new Error('合成读取失败'));
  await h.read();
  assert.equal(h.$('rcFrozenCount').textContent, '—');
  assert.match(h.$('rcFrozenWarn').textContent, /合成读取失败/);
  assert.doesNotMatch(h.$('rcFrozenList').innerHTML, /现在没有冻结任务/);
  h.setFrozen(response([], false));
  await h.read();
  assert.equal(h.$('tabBadge').hidden, false);
  h.setFrozen(response([], true));
  await h.read();
  assert.equal(h.$('tabBadge').hidden, true);
  assert.equal(h.$('tabBadge').title, '');
});


const paged = (items, total, nextCursor = null) => ({
  ...response(items, items.length === total), total, nextCursor
});

test('准确总数包括第 1001 条，向后和返回时只请求选中的页', async () => {
  const next = "cGFnZTI";
  const recent = {...oldTask, id: "fixture-recent", title: "第一页较新"};
  const oldest = {...oldTask, id: "fixture-oldest", title: "较早冻结任务"};
  const h = monitor(paged([recent], 1001, next), [1], [2]);
  h.setFrozen(paged([oldest], 1001), "frozen?cursor=" + next);
  await h.read();
  assert.equal(h.$('rcFrozenCount').textContent, '1001');
  assert.equal(h.$('tabBadge').textContent, 1003);
  assert.equal(h.$('tabBadge').title, '');
  assert.equal(h.$('rcFrozenWarn').hidden, true);
  assert.equal(h.$('rcFrozenNav').hidden, false);
  assert.equal(h.$('rcFrozenPrev').disabled, true);
  assert.match(h.$('rcFrozenPageStatus').textContent, /第 1 页.*1001 条/);
  await h.$('rcFrozenNext').click();
  assert.match(h.$('rcFrozenList').innerHTML, /较早冻结任务/);
  assert.equal(h.$('rcFrozenNext').disabled, true);
  assert.equal(h.$('rcFrozenPrev').disabled, false);
  assert.equal(h.$('rcFrozenPageStatus').focused, 1);
  assert.match(h.$('rcFrozenPageStatus').textContent, /第 2 页/);
  await h.$('rcFrozenPrev').click();
  assert.match(h.$('rcFrozenList').innerHTML, /第一页较新/);
  assert.deepEqual(h.calls, ['frozen', 'state', 'retained', 'frozen', 'frozen?cursor='+next, 'frozen']);
});

test('分页失联保留当前页并提示；空的较早页不冒充总数零', async () => {
  const next = "cGFnZTI";
  const h = monitor(paged([oldTask], 1020, next));
  h.setFrozen(new Error('合成分页连接故障'), 'frozen?cursor='+next);
  await h.read();
  await h.$('rcFrozenNext').click();
  assert.match(h.$('rcFrozenWarn').textContent, /合成分页连接故障/);
  assert.match(h.$('rcFrozenList').innerHTML, /合成冻结任务/);
  assert.match(h.$('rcFrozenPageStatus').textContent, /第 1 页/);
  h.setFrozen(paged([], 1), 'frozen?cursor='+next);
  await h.$('rcFrozenNext').click();
  assert.equal(h.$('rcFrozenCount').textContent, '1');
  assert.match(h.$('rcFrozenList').innerHTML, /此页当前没有条目/);
  assert.doesNotMatch(h.$('rcFrozenList').innerHTML, /现在没有冻结任务/);
  h.setFrozen(paged([], 0));
  await h.$('rcFrozenFirst').click();
  assert.equal(h.$('rcFrozenCount').textContent, '0');
  assert.equal(h.$('rcFrozenNav').hidden, true);
  assert.equal(h.$('rcFrozenTitle').focused, 1);
});


test('用户点下一页可越过已有轮询，迟到刷新不能覆盖；强制刷新也不抢导航', async () => {
  const cursor = 'cGFnZTI';
  const navURL = 'frozen?cursor='+cursor;
  const first = {...oldTask, title: '第一页'};
  const second = {...oldTask, title: '目标第二页'};
  const h = monitor(paged([first], 2, cursor));
  await h.read();
  const background = deferred(), navigate = deferred();
  h.setFrozen(background.promise);
  h.setFrozen(navigate.promise, navURL);
  const poll = h.poll();
  assert.equal(h.calls.at(-1), 'frozen');
  assert.equal(h.$('rcFrozenNext').disabled, false);
  await h.$('rcFrozenNext').click();
  assert.equal(h.calls.at(-1), navURL);
  assert.equal(h.$('rcFrozenNext').disabled, true);
  const count = h.calls.length;
  await h.refresh();
  assert.equal(h.calls.length, count);
  navigate.resolve(paged([second], 2));
  await drain();
  background.resolve(paged([{...oldTask, title: '迟到的第一页'}], 99, cursor));
  await poll;
  assert.equal(h.$('rcFrozenCount').textContent, '2');
  assert.match(h.$('rcFrozenList').innerHTML, /目标第二页/);
  assert.match(h.$('rcFrozenPageStatus').textContent, /第 2 页/);
  assert.equal(h.document.activeElement, h.$('rcFrozenPageStatus'));
});

test('过期的后台故障不报错；翻页失败保留页面并把焦点还给重试按钮', async () => {
  const cursor = 'cGFnZTI';
  const navURL = 'frozen?cursor='+cursor;
  const h = monitor(paged([oldTask], 2, cursor));
  await h.read();
  const background = deferred(), navigate = deferred();
  h.setFrozen(background.promise);
  h.setFrozen(navigate.promise, navURL);
  const poll = h.poll();
  const button = h.$('rcFrozenNext');
  await button.click();
  // Disabling the focused button can move focus to body in real browsers.
  h.document.activeElement = h.document.body;
  background.reject(new Error('已过期的后台故障'));
  await poll;
  assert.equal(h.$('rcFrozenWarn').hidden, true);
  navigate.reject(new Error('本次导航故障'));
  await drain();
  assert.match(h.$('rcFrozenWarn').textContent, /本次导航故障/);
  assert.doesNotMatch(h.$('rcFrozenWarn').textContent, /已过期/);
  assert.match(h.$('rcFrozenPageStatus').textContent, /第 1 页/);
  assert.equal(button.disabled, false);
  assert.equal(h.document.activeElement, button);
});

test('翻页完成时不会抢走用户已移到别处的焦点', async () => {
  const cursor = 'cGFnZTI';
  const h = monitor(paged([oldTask], 2, cursor));
  await h.read();
  const navigate = deferred();
  h.setFrozen(navigate.promise, 'frozen?cursor='+cursor);
  await h.$('rcFrozenNext').click();
  const search = h.$('rcSearch');
  search.focus();
  navigate.resolve(paged([{...oldTask, title: '目标第二页'}], 2));
  await drain();
  assert.match(h.$('rcFrozenList').innerHTML, /目标第二页/);
  assert.equal(h.document.activeElement, search);
  assert.equal(h.$('rcFrozenPageStatus').focused, 0);
});

test('冻结 GET 缺失或畸形不会创建坏角标快照或把已知数改为零', async () => {
  const h = monitor(undefined, [1]);
  await h.read();
  assert.equal(h.$('rcFrozenCount').textContent, '—');
  assert.match(h.$('rcFrozenWarn').textContent, /格式错误/);
  assert.equal(h.$('tabBadge').textContent, '…');
  assert.match(h.$('tabBadge').title, /暂时无法确认/);
  h.setFrozen(paged([oldTask], 1));
  await h.read();
  assert.equal(h.$('tabBadge').textContent, 2);
  for (const bad of [null, {}, {items: null}, {ok: false, items: []}, paged([oldTask], 0), new Error('not found')]) {
    h.setFrozen(bad);
    await h.read();
    assert.equal(h.$('rcFrozenCount').textContent, '—');
    assert.match(h.$('rcFrozenList').innerHTML, /合成冻结任务/);
    assert.equal(h.$('tabBadge').textContent, '…');
    assert.match(h.$('tabBadge').title, /上次成功更新/);
    assert.equal(h.$('tabBadge').hidden, false);
  }
});

test('任一清单失败或保留枚举不完整，恢复三份清单后才显示新总数', async () => {
  for (const [route, reply] of [['state', new Error('down')], ['retained', {items:[], enumerationOk:false}],
                                ['frozen', {items:[oldTask], total:-1}]]) {
    const h = monitor(paged([oldTask], 27), [1], [2]);
    await h.read();
    assert.equal(h.$('tabBadge').textContent, 29);
    h.setFrozen(reply, route);
    await h.refreshBadge();
    assert.equal(h.$('tabBadge').textContent, '…');
    h.setFrozen({items:[]}, route);
    h.setFrozen(paged([],0));
    await h.refreshBadge();
    assert.equal(h.$('tabBadge').textContent, route==='frozen'?2:1);
    assert.equal(h.$('tabBadge').title, '');
  }
});

test('失败前发出的慢请求不能使过期数字复活', async () => {
  const h = monitor(paged([oldTask], 29));
  await h.read();
  const slow = deferred();
  h.setFrozen(slow.promise, 'state');
  const pending = h.refreshBadge();
  h.setFrozen(new Error('offline'));
  await h.refresh();
  slow.resolve({items:[]});
  await pending;
  assert.equal(h.$('tabBadge').textContent, '…');
  h.setFrozen(paged([],0));
  await h.refreshBadge();
  assert.equal(h.$('tabBadge').hidden, true);
});

test('恢复框与列表逐项区分任务、外部、预算与旧记录，不发起恢复', async () => {
  const failures = [
    {agent:'A', failureClass:'material_missing', healthRequired:false},
    {agent:'B', failureClass:'material_missing', healthRequired:true},
    {agent:'C', failureClass:'worker_seat_stale', healthRequired:false},
    {agent:'D', failureClass:'receipt_reported_blocked', healthRequired:false},
    {agent:'E', outputBudget:true}, {agent:'F', failureClass:'unknown'},
  ];
  const h = monitor(paged([{...oldTask,failures}], 1));
  await h.read();
  h.$('fzDialog').showModal=()=>{};
  h.$('rcFrozenList').events.click({target:{closest:()=>({dataset:{fz:0}, hasAttribute:()=>false})}});
  for(const message of [h.$('rcFrozenList').innerHTML,h.$('fzCaution').textContent]){
    for(const phrase of ['原始材料','节点健康','席位','权限或范围','拆小','旧记录']) assert.ok(message.includes(phrase));
    assert.equal(message.split('无需重测节点').length-1, 3);
  }
  assert.match(h.$('fzCaution').textContent,/B：请核对节点健康/);
  assert.deepEqual(h.calls,['frozen','state','retained','frozen']);
});

test('任一清单超时都标记过期，只有三路重读成功后才可信', async () => {
  for (const route of ['state','retained','frozen']) {
    const h = monitor(paged([oldTask],26), [1,2,3]);
    await h.read();
    assert.equal(h.$('tabBadge').textContent, 29);
    h.setFrozen('hang', route);
    const pending = h.refreshBadge();
    h.timeout();
    await pending;
    assert.equal(h.$('tabBadge').textContent, '…');
    h.setFrozen({items:[]}, 'state');
    h.setFrozen({items:[]}, 'retained');
    h.setFrozen(paged([],0));
    await h.refresh();
    assert.equal(h.$('tabBadge').textContent, '…');
    await h.refreshBadge();
    assert.equal(h.$('tabBadge').hidden, true);
  }
});

test('保留物单独轮询不完整时也撤下旧数', async () => {
  const h = monitor(paged([],0), [1]);
  await h.read();
  assert.equal(h.$('tabBadge').textContent, 1);
  h.setFrozen({items:[], enumerationOk:false},'retained');
  await h.readKept();
  assert.equal(h.$('tabBadge').textContent, '…');
  h.setFrozen({items:[], enumerationOk:true},'retained');
  await h.readKept();
  assert.equal(h.$('tabBadge').textContent, '…');
  await h.refreshBadge();
  assert.equal(h.$('tabBadge').textContent, 1);
});

test('翻页无响应时允许超时，保留原页并能再次前进', async () => {
  const h=monitor(paged([oldTask],2,'page2'));
  await h.read();
  h.setFrozen('hang','frozen?cursor=page2');
  await h.$('rcFrozenNext').click();
  assert.equal(h.$('rcFrozenNext').disabled,true);
  h.timeout();
  await drain();
  assert.equal(h.$('rcFrozenNext').disabled,false);
  assert.equal(h.$('tabBadge').textContent,'…');
  assert.match(h.$('rcFrozenList').innerHTML,/合成冻结任务/);
  h.setFrozen(paged([{...oldTask,title:'第二页任务'}],2),'frozen?cursor=page2');
  await h.$('rcFrozenNext').click();
  assert.match(h.$('rcFrozenList').innerHTML,/第二页任务/);
  await h.refreshBadge();
  assert.equal(h.$('tabBadge').textContent,2);
});

test('畸形行不进入页面和角标，保留上一页并等待下一次完整读取', async () => {
  const h=monitor(paged([oldTask],2,'page2'));
  await h.read();
  for(const row of [null,{}, {...oldTask, failures:[null]}, {...oldTask,succeeded:42}]) {
    h.setFrozen(paged([row],1));
    await h.read();
    assert.match(h.$('rcFrozenList').innerHTML,/合成冻结任务/);
    assert.equal(h.$('rcFrozenCount').textContent,'—');
    assert.equal(h.$('tabBadge').textContent,'…');
  }
});

test('没有原生超时接口时，定时器也会结束读请求并释放资源', async () => {
  let fire, cleared=false, signals=[];
  const box=vm.createContext({
    AbortController,
    setTimeout(fn,ms){assert.equal(ms,25000); fire=fn; return 7;},
    clearTimeout(id){assert.equal(id,7); cleared=true;},
    api(route,body,signal){signals.push(signal);return new Promise(()=>{});}
  });
  vm.runInContext(sourceBlock('  function readQueues(', '  function renderFrozenNav('), box);
  const attempt=box.readQueues('state','retained','frozen');
  fire();
  await assert.rejects(attempt,/清单读取超时/);
  assert.equal(signals.length,3);
  assert.ok(cleared && signals.every(signal=>signal.aborted));
});

test('清单响应头到达后超时与无效正文分别提示',async()=>{
  const api=sourceBlock('  async function api(path, body, signal)', '  let valueQueueBusy=');
  for(const aborted of [true,false]){
    const read=vm.runInNewContext(api+'\napi',{fetch:async()=>({ok:true,status:200,
      json:async()=>{throw Object.assign(new Error('body'),{name:aborted?'AbortError':'SyntaxError'});}})});
    await assert.rejects(read('frozen',undefined,{aborted}),aborted?/超时/:/无法解析/);
  }
});
