const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const page = fs.readFileSync(path.join(__dirname, '../xiaoba-monitor.html'), 'utf8');
const counters = page.slice(page.indexOf('const HIST ='), page.indexOf('// 拓扑\n'));
const opsBlock = page.slice(page.indexOf('function opsUnavailableText('), page.indexOf('function renderAll('));
const connection = page.slice(page.indexOf('function setConn('), page.indexOf('function onData('));

test('overview uses current projections and clears counts and ops when unavailable', () => {
  const elements = new Map();
  function getElementById(id) {
    if (!elements.has(id)) {
      const value = {};
      elements.set(id, {value, querySelector: selector => selector === 'canvas' ? {} : value});
    }
    return elements.get(id);
  }
  const document = {getElementById, documentElement: {}};
  const context = vm.createContext({
    document, getComputedStyle: () => ({getPropertyValue: () => ''}), window: {},
  });
  vm.runInContext(`${counters}\n${opsBlock}\n${connection}`, context);
  function render(pool, queue, ops) {
    context.snapshot = {
      nodeHealth: pool, reviewQueue: queue, ops, metrics: {healthyAgents: 2, pendingReview: 0},
    };
    vm.runInContext('ingest(snapshot); renderKpis(); renderOps()', context);
  }
  function values() {
    return ['poolReady', 'reviewQueueSize'].map(key => getElementById(`kpi-${key}`).value.textContent);
  }
  const sampleOps = {
    available: true,
    todayLedger: {available: true, items: [], problems: []},
    weeklyScores: {available: true, items: [], problems: []},
    permanentRanking: {available: true, state: 'empty', items: [], problems: []},
    b19: {available: true, items: [], problems: []},
  };
  render({source: 'agent_pool', available: true, ready: 5, enabled: 5}, {online: true, pending: 25}, sampleOps);
  assert.deepEqual(values(), ['5 / 5', '25']);
  assert.match(getElementById('opsRanking').innerHTML, /data-state="empty"/);
  render({source: 'agent_pool', available: true, ready: 0, enabled: 0}, {online: true, pending: 0}, sampleOps);
  assert.deepEqual(values(), ['0 / 0', '0']);
  render({source: 'agent_pool', available: true, ready: 1, enabled: 3}, {online: true, pending: 4}, sampleOps);
  assert.deepEqual(values(), ['1 / 3', '4']);
  render({source: 'unavailable', available: false, ready: null, enabled: null}, {online: false, pending: 0}, null);
  assert.deepEqual(values(), ['—', '—']);
  assert.match(getElementById('opsRanking').innerHTML, /data-state="error"/);
  render(undefined, undefined, undefined);
  assert.deepEqual(values(), ['—', '—']);
  render({source: 'agent_pool', available: true, ready: 5, enabled: 5}, {online: true, pending: 25}, sampleOps);
  vm.runInContext('setConn("down", "状态服务不可达")', context);
  assert.deepEqual(values(), ['—', '—']);
  assert.match(getElementById('opsRanking').innerHTML, /data-state="error"/);
  assert.doesNotMatch(getElementById('opsRanking').innerHTML, /暂无正式经验/);
});

test('opsTodayHtml renders real outcome, executor fallback, completion time, and separate attempts column', () => {
  const context = vm.createContext({
    esc: s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c])),
  });
  vm.runInContext(opsBlock, context);

  const html = context.opsTodayHtml({
    available: true,
    problems: [],
    items: [
      {
        task_id: '6f28f3f3',
        title: '跟踪模板与目标可搜索范围分别设定',
        status: 'completed',
        result_status: 'completed',
        result_label: '已完成',
        executor: ['codex'],
        executor_text: 'codex',
        completed_at: '2026-12-10 09:58:23',
        attempts: 0,
        max_attempts: 1,
        attempts_text: '0/1',
      },
      {
        task_id: 'abcd1234',
        title: '无执行者排队任务 <script>',
        status: 'pending',
        result_status: 'pending',
        result_label: '排队中',
        executor: [],
        completed_at: null,
        attempts: 0,
        max_attempts: 3,
      },
      {
        task_id: 'deadbeef',
        title: '失败任务示例',
        status: 'failed',
        result_status: 'failed',
        result_label: '失败',
        executor: ['AGY-Flash', 'DSH'],
        executor_text: 'AGY-Flash、DSH',
        completed_at: null,
        completed_at_text: '—',
        attempts: 2,
        max_attempts: 3,
        attempts_text: '2/3',
        error: '上游超时',
      },
      {
        task_id: 'noevdone',
        title: '缺完成证据的已完成任务',
        status: 'completed',
        result_status: 'completed',
        result_label: '已完成',
        executor: [],
        executor_text: '未记录执行者',
        completed_at: null,
        completed_at_text: '未记录',
        attempts: 1,
        max_attempts: 1,
        attempts_text: '1/1',
      },
    ],
  });

  // 表头包含 5 个独立语义列（尝试次数单列）
  assert.match(html, /<th scope="col">任务<\/th>/);
  assert.match(html, /<th scope="col">结果<\/th>/);
  assert.match(html, /<th scope="col">执行者<\/th>/);
  assert.match(html, /<th scope="col">完成时间<\/th>/);
  assert.match(html, /<th scope="col" class="r">尝试次数<\/th>/);
  // 真实结果与尝试次数分离，绝不把 0/1 渲染成结果，绝不把缺失执行者写成未占用
  assert.match(html, /<td data-label="结果"><span class="pill ok">已完成<\/span><\/td>/);
  assert.match(html, /<td data-label="执行者" class="">codex<\/td>/);
  assert.match(html, /<td data-label="完成时间" class="op-num op-time">2026-12-10 09:58:23<\/td>/);
  assert.match(html, /<td data-label="尝试次数" class="r op-num">0\/1<\/td>/);
  assert.match(html, /<td data-label="执行者" class="op-muted">未记录执行者<\/td>/);
  assert.match(html, /<td data-label="完成时间" class="op-num op-time op-muted">—<\/td>/);
  assert.match(html, /<td data-label="完成时间" class="op-num op-time op-muted">未记录<\/td>/);
  assert.match(html, /<td data-label="尝试次数" class="r op-num">0\/3<\/td>/);
  assert.match(html, /<td data-label="结果"><span class="pill down" title="上游超时">失败<\/span><\/td>/);
  assert.match(html, /<td data-label="执行者" class="">AGY-Flash、DSH<\/td>/);
  assert.match(html, /<td data-label="尝试次数" class="r op-num">2\/3<\/td>/);
  assert.doesNotMatch(html, /未占用/);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;script&gt;/);

  // 未显式传 completed_at_text 的已完成任务缺完成时间时，前端仍兜底显示“未记录”
  const fallbackUnrecorded = context.opsTodayHtml({
    available: true,
    problems: [],
    items: [{task_id: 'legacy01', title: '缺事件完成项', status: 'completed', executor: [], completed_at: null}],
  });
  assert.match(fallbackUnrecorded, /<td data-label="完成时间" class="op-num op-time op-muted">未记录<\/td>/);

  // 空态与不可用态
  assert.match(context.opsTodayHtml({available: true, items: [], problems: []}), /今天暂无任务记录/);
  assert.match(context.opsTodayHtml({available: false, items: [], problems: ['数据库不可读']}), /读取不可用：数据库不可读/);
  assert.match(context.opsTodayHtml({available: true, items: null, problems: []}), /读取不可用：台账数据格式无效/);
});

test('opsRankingHtml strictly distinguishes empty state from unavailable, all-dirty, and partial anomalies', () => {
  const context = vm.createContext({
    esc: s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c])),
  });
  vm.runInContext(opsBlock, context);

  // 1) 正常空态
  const emptyHtml = context.opsRankingHtml({available: true, state: 'empty', items: [], problems: []});
  assert.match(emptyHtml, /data-state="empty"/);
  assert.match(emptyHtml, /暂无正式经验复用记录/);
  assert.doesNotMatch(emptyHtml, /异常/);
  assert.doesNotMatch(emptyHtml, /读取不可用/);

  // 2) 不可用异常（账本不可读 / 事件链损坏）
  const unavailHtml = context.opsRankingHtml({available: false, state: 'error', items: [], problems: ['event chain is invalid']});
  assert.match(unavailHtml, /data-state="error"/);
  assert.match(unavailHtml, /正式复用排名异常/);
  assert.match(unavailHtml, /event chain is invalid/);
  assert.doesNotMatch(unavailHtml, /暂无正式经验/);

  // 3) 全部记录异常被隔离（available=true 但 items=[] 且 problems 非空）：必须判异常，绝不显示空态
  const allDirtyHtml = context.opsRankingHtml({available: true, state: 'error', items: [], problems: ['e1#2 memory.reuse_scored: invalid']});
  assert.match(allDirtyHtml, /data-state="error"/);
  assert.match(allDirtyHtml, /正式复用排名异常/);
  assert.match(allDirtyHtml, /e1#2 memory\.reuse_scored: invalid/);
  assert.doesNotMatch(allDirtyHtml, /暂无正式经验/);
  assert.doesNotMatch(allDirtyHtml, /data-state="empty"/);

  // 4) 部分记录异常（降级）：顶部显式提示异常，同时展示剩余可信排名
  const degradedHtml = context.opsRankingHtml({
    available: true, state: 'degraded',
    items: [{source_task_id: 'S-OK', score: 2, used: 3}],
    problems: ['e9#4 invalid binding'],
  });
  assert.match(degradedHtml, /data-state="degraded"/);
  assert.match(degradedHtml, /正式复用排名部分异常/);
  assert.match(degradedHtml, /e9#4 invalid binding/);
  assert.match(degradedHtml, /#1 S-OK/);
  assert.match(degradedHtml, /2 分 · 3 次应用/);
  assert.doesNotMatch(degradedHtml, /暂无正式经验/);

  // 5) 正常排名
  const okHtml = context.opsRankingHtml({
    available: true, state: 'ok',
    items: [{source_task_id: 'S1', score: 3, used: 2}],
    problems: [],
  });
  assert.match(okHtml, /data-state="ok"/);
  assert.match(okHtml, /#1 S1/);
  assert.match(okHtml, /3 分 · 2 次应用/);
  assert.doesNotMatch(okHtml, /异常/);

  // 6) 返回结构异常（items 非数组）或 null
  assert.match(context.opsRankingHtml({available: true, items: null, problems: []}), /data-state="error"/);
  assert.match(context.opsRankingHtml(null), /data-state="error"/);
});

test('local cooldown alert opens the correct drawer only after user click', () => {
  const make=()=>({hidden:true,children:[],setAttribute(){},replaceChildren(){this.children=[]},
      append(...args){this.children.push(...args)},addEventListener(key,fn){this[key]=fn}});
  const context=vm.createContext({document:{createElement:make}});
  const root=make(),calls=[];
  const source=page.slice(page.indexOf("function watchPoolCooling("),page.indexOf('document.addEventListener("DOMContentLoaded",()=>watchPoolCooling'));
  vm.runInContext(source,context);
  let refresh;
  context.watchPoolCooling({watch:fn=>{refresh=fn},open:n=>calls.push(n.node_id)},root);
  const node={name:'<TEST>',node_id:'A',enabled:true,readiness:{reason:'cooldown',failure_code:'external_upstream',failure_label:'外部服务失败，重试安全性未确认',
       failures:3,last_failure_at:1800000000,cooldown_until:1800001800}};
  const input={nodes:[node,{...node,node_id:'B',removed:true},{...node,node_id:'C',enabled:false}]};
  refresh(input,true);
  assert.equal(root.hidden,false);assert.equal(root.children.length,2);
  const [title,text,button]=root.children[0].children;
  assert.match(title.textContent,/^<TEST>/);
  assert.match(text.textContent,/外部服务失败，重试安全性未确认/);
  assert.match(text.textContent,/external_upstream/);
  assert.match(text.textContent,/连续失败 3 次/);
  assert.match(root.children[1].textContent,/冻结任务仍须本人恢复/);
  assert.deepEqual(calls,[]);button.click();assert.deepEqual(calls,['A']);
  delete node.readiness.failure_label;
  node.readiness.failure_code='unknown_future';
  refresh(input,false);assert.equal(root.children[0].children[2].disabled,true);
  assert.match(root.children[0].children[1].textContent,/原因待核实/);
  refresh({nodes:[]},true);assert.equal(root.hidden,true);button.click();assert.deepEqual(calls,['A']);
  refresh(null,false);assert.match(root.textContent,/无法核对/);
});
