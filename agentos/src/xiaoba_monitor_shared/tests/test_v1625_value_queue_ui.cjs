'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const JS_PATH = path.resolve(__dirname, '../monitor-review-center.js');
const SRC = fs.readFileSync(JS_PATH, 'utf8');

function makeEl(tag = 'div', id = '') {
  const el = {
    tagName: tag.toUpperCase(),
    id,
    className: '',
    textContent: '',
    href: '',
    type: '',
    disabled: false,
    colSpan: 1,
    style: {},
    children: [],
    listeners: {},
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = [...nodes]; },
    addEventListener(ev, fn) { this.listeners[ev] = fn; },
  };
  return el;
}

function collectText(el) {
  return [el.textContent || '', ...el.children.map(collectText)].join(' ');
}

function findByTag(el, tag) {
  const out = [];
  if (el.tagName === tag.toUpperCase()) out.push(el);
  for (const child of el.children) out.push(...findByTag(child, tag));
  return out;
}

// Extract refreshValueQueue function snippet from monitor-review-center.js for isolated VM test
const start = SRC.indexOf('let valueQueueBusy=false;');
const end = SRC.indexOf('async function dispatchValueReview(');
assert.ok(start > 0 && end > start, 'refreshValueQueue block must exist in monitor-review-center.js');
const snippet = SRC.slice(start, end) + '\nthis.__refreshValueQueue = refreshValueQueue;\n';

async function runCase(items) {
  const els = {
    valueReviewRows: makeEl('tbody', 'valueReviewRows'),
    valueReviewSummary: makeEl('span', 'valueReviewSummary'),
    valueReviewMessage: makeEl('div', 'valueReviewMessage'),
  };
  const sandbox = {
    setTimeout, clearTimeout, AbortController,
    $: (id) => els[id],
    document: { createElement: (tag) => makeEl(tag) },
    fetch: async () => ({
      ok: true,
      status: 200,
      json: async () => ({ ok: true, items }),
    }),
    dispatchValueReview: () => {},
    encodeURIComponent,
  };
  vm.createContext(sandbox);
  vm.runInContext(snippet, sandbox);
  await sandbox.__refreshValueQueue();
  return els;
}

(async () => {
  const els = await runCase([
    {
      task_id: 't-normal',
      candidate_sha256: 'a'.repeat(64),
      reason: 'no_scoring_source',
      queue_status: 'awaiting_value_review',
      queue_error: null,
      allowed_actions: ['dispatch'],
      dispatch: { status: 'not_started', request_id: null, reason: '' },
    },
    {
      task_id: 't-blocked',
      candidate_sha256: 'b'.repeat(64),
      reason: '待评分事件需要人工核对',
      queue_status: 'blocked_event',
      queue_error: '同一任务与候选哈希存在冲突的待评分事件',
      allowed_actions: [],
      dispatch: { status: 'blocked', request_id: null, reason: '同一任务与候选哈希存在冲突的待评分事件' },
    },
    {
      task_id: 't-started',
      candidate_sha256: 'c'.repeat(64),
      reason: 'no_scoring_source',
      queue_status: 'awaiting_value_review',
      queue_error: null,
      allowed_actions: ['dispatch'],
      dispatch: { status: 'started', request_id: 'req-c', reason: '' },
    },
    {
      task_id: 't-needs-info',
      candidate_sha256: 'd'.repeat(64),
      reason: 'no_scoring_source',
      queue_status: 'awaiting_value_review',
      queue_error: null,
      allowed_actions: ['view_review'],
      dispatch: { status: 'needs_info', request_id: 'req-d', reason: '两份评分回执已齐，有审查员要求补充材料。' },
    },
  ]);

  const rows = els.valueReviewRows.children;
  assert.equal(rows.length, 4);

  // Row 0: normal un-dispatched -> dispatch button "开始评分"
  assert.equal(findByTag(rows[0], 'BUTTON').length, 1);
  assert.equal(findByTag(rows[0], 'BUTTON')[0].textContent, '开始评分');

  // Row 1: blocked_event -> ZERO dispatch buttons, shows 待人工核对 + diagnostic text!
  assert.equal(findByTag(rows[1], 'BUTTON').length, 0);
  const blockedText = collectText(rows[1]);
  assert.ok(blockedText.includes('待人工核对'), blockedText);
  assert.ok(blockedText.includes('存在冲突的待评分事件'), blockedText);
  assert.ok(blockedText.includes('不可直接派工'), blockedText);

  // Row 2: started -> "继续评分" button
  assert.equal(findByTag(rows[2], 'BUTTON').length, 1);
  assert.equal(findByTag(rows[2], 'BUTTON')[0].textContent, '继续评分');

  // Row 3: needs_info -> ZERO dispatch buttons, link to /open-review?request=req-d
  assert.equal(findByTag(rows[3], 'BUTTON').length, 0);
  const links = findByTag(rows[3], 'A');
  assert.equal(links.length, 1);
  assert.equal(links[0].href, '/open-review?request=req-d');

  console.log('test_v1625_value_queue_ui.cjs: 4/4 scenarios passed');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
