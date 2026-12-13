'use strict';

// 独立验收用例（第二项 · 前端）——今日台账与正式复用排名的渲染契约。
// 只读取真实 monitor/xiaoba-monitor.html 的实现片段到 VM 中验证，不修改实现、不启动服务。
//
// 验收口径：真实结果 / 未记录执行者 / 真实完成时间 / 尝试次数单列；
// 正常空榜与读取异常必须显示成两种不同状态。
//
// 运行：node --test monitor/tests/test_indep_accept_item2_ledger_ui.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const PAGE = path.join(__dirname, '..', 'xiaoba-monitor.html');
const SRC = fs.readFileSync(PAGE, 'utf8');

const escLine = SRC.slice(SRC.indexOf('const esc ='), SRC.indexOf('\n', SRC.indexOf('const esc =')));
const opsStart = SRC.indexOf('function opsUnavailableText(');
const opsEnd = SRC.indexOf('function renderAll(');
assert.ok(SRC.indexOf('const esc =') > 0 && opsStart > 0 && opsEnd > opsStart,
  'xiaoba-monitor.html must expose esc and the ops render block');

function load() {
  const sandbox = {};
  vm.createContext(sandbox);
  vm.runInContext(`${escLine}\n${SRC.slice(opsStart, opsEnd)}\n`
    + 'this.__today = opsTodayHtml; this.__ranking = opsRankingHtml;\n', sandbox, {filename: PAGE});
  return {today: sandbox.__today, ranking: sandbox.__ranking};
}

test('台账行：已完成 + 未记录执行者 + 完成时间未记录 + 尝试次数单列', () => {
  const {today} = load();
  const html = today({
    available: true,
    problems: [],
    items: [{
      task_id: 'T-author', title: '验收任务', result_status: 'completed', result_label: '已完成',
      executor: [], executor_text: '未记录执行者', completed_at: null, completed_at_text: '未记录',
      attempts: 2, max_attempts: 3, attempts_text: '2/3', progress: '已完成',
    }],
  });
  assert.match(html, /<th scope="col">结果<\/th>/);
  assert.match(html, /<th scope="col">执行者<\/th>/);
  assert.match(html, /<th scope="col">完成时间<\/th>/);
  assert.match(html, /<th scope="col" class="r">尝试次数<\/th>/);
  assert.match(html, /已完成/);
  assert.match(html, /未记录执行者/);
  assert.match(html, /data-label="完成时间"[^>]*>未记录</);
  assert.match(html, /data-label="尝试次数"[^>]*>2\/3</);
  // 尝试次数不得冒充完成时间或结果。
  assert.doesNotMatch(html, /data-label="完成时间"[^>]*>2\/3</);
});

test('台账行：真实执行者与真实完成时间原样显示', () => {
  const {today} = load();
  const html = today({
    available: true,
    problems: [],
    items: [{
      task_id: 'T-real', title: '验收任务', result_status: 'completed', result_label: '已完成',
      executor: ['主力实现节点'], executor_text: '主力实现节点',
      completed_at: '2026-12-10 10:00:00', completed_at_text: '2026-12-10 10:00:00',
      attempts: 1, max_attempts: 1, attempts_text: '1/1',
    }],
  });
  assert.match(html, /主力实现节点/);
  assert.match(html, /2026-12-10 10:00:00/);
  assert.doesNotMatch(html, /未记录执行者/);
});

test('台账：正常空榜与读取异常是两种不同状态', () => {
  const {today} = load();
  const empty = today({available: true, items: [], problems: []});
  assert.match(empty, /data-state="empty"/);
  assert.match(empty, /今天暂无任务记录/);

  const error = today({available: false, items: [], problems: ['tasks 表不可读']});
  assert.match(error, /data-state="error"/);
  assert.match(error, /读取不可用/);
  assert.doesNotMatch(error, /今天暂无任务记录/);

  const malformed = today({available: true, problems: []});
  assert.match(malformed, /data-state="error"/);
  assert.match(malformed, /台账数据格式无效/);
});

test('排名：空态、异常、部分异常与正常四态互不混淆', () => {
  const {ranking} = load();
  const empty = ranking({available: true, state: 'empty', items: [], problems: []});
  assert.match(empty, /data-state="empty"/);
  assert.match(empty, /空态 · 账本正常/);

  const error = ranking({available: false, state: 'error', items: [], problems: ['event chain is invalid']});
  assert.match(error, /data-state="error"/);
  assert.match(error, /正式复用排名异常/);
  assert.doesNotMatch(error, /空态 · 账本正常/);

  const isolated = ranking({available: true, state: 'error', items: [], problems: ['评分 3 身份字段无效，已隔离']});
  assert.match(isolated, /data-state="error"/);
  assert.match(isolated, /非空态/);

  const degraded = ranking({
    available: true, state: 'degraded',
    items: [{source_task_id: 'CAND-1', score: 12, used: 2}],
    problems: ['评分 4 身份字段无效，已隔离'],
  });
  assert.match(degraded, /data-state="degraded"/);
  assert.match(degraded, /部分异常/);
  assert.match(degraded, /CAND-1/);

  const ok = ranking({available: true, state: 'ok', items: [{source_task_id: 'CAND-2', score: 3, used: 1}], problems: []});
  assert.match(ok, /data-state="ok"/);
  assert.doesNotMatch(ok, /异常/);
});
