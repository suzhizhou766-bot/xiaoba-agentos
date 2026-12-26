'use strict';

// Runs the real "Agent 池 · 独立审查材料" script (native-center.js) in a VM with
// DOM/fetch substitutes. No service is started and no real candidate is read.
// Guards the projection from /api/open-review/materials into each row's
// "下一步谁做什么" text, authoritative validation tri-state and card navigation.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const {review} = require('./_source_layout.cjs').sourceLayout(__dirname);
const SCRIPT = path.join(review, 'native-center.js');
const SRC = fs.readFileSync(SCRIPT, 'utf8');
const SHA = 'a'.repeat(64);
const OLD_SHA = 'b'.repeat(64);

function validation(state, extra = {}) {
  return {
    available: true, state, ready: state === 'ready_for_final', required: true,
    kind: 'method', route: null, checks: [], reasons: [], disagreement: false,
    rounds_used: 0, trial_count: 0, ...extra,
  };
}

function material(id, extra = {}) {
  return {
    packet_id: 'packet-' + id, request_id: 'request-' + id, candidate_id: id,
    candidate_sha256: SHA, title: '候选 ' + id, review_type: 'new_experience',
    plan_revision: 1, ack_at: 2_000_000_000, current: true, request_state: 'submitted',
    candidate_status: 'pending_delivery_review', same_version: true,
    candidate_action: 'review',
    candidate_action_reason: '进入原卡可核对正文，并按当前状态作出裁决。',
    verdicts: [
      {reviewer_id: 'AGY-Flash', verdict: 'PASS', score: 8},
      {reviewer_id: 'DSH', verdict: 'PASS', score: 8},
    ],
    decisions: [],
    validation: validation('awaiting_trial'),
    ...extra,
  };
}

const MATERIALS = [
  material('pending'),
  material('approved', {
    candidate_status: 'delivery_approved', candidate_action: 'view',
    candidate_action_reason: '初审已有结果。请在原卡查看验证进度及当前可执行的操作。',
    validation: validation('validation_basis_confirmation_required', {
      route: 'real_task_acceptance', checks: ['real_task_acceptance'],
      reasons: ['终审前需确认方法主张分类、核验路线及本条真实任务证据的适用范围'],
    }),
  }),
  material('awaiting', {
    candidate_status: 'delivery_approved', candidate_action: 'view',
    validation: validation('awaiting_trial', {
      reasons: ['尚未关联隔离验证任务'], rounds_used: 0, trial_count: 0}),
  }),
  material('verifying', {
    candidate_status: 'delivery_approved', candidate_action: 'view',
    validation: validation('trial_running', {route: 'sandbox', checks: ['sandbox']}),
  }),
  material('paused', {
    candidate_status: 'delivery_approved', candidate_action: 'view',
    validation: validation('validation_paused', {
      reasons: ['外部环境异常：网关 503，等待恢复后重试'], rounds_used: 1, trial_count: 1,
    }),
  }),
  material('final', {
    candidate_status: 'pending_final_review', candidate_action: 'view',
    candidate_action_reason: '终审发布待完成。可在原卡查看记录和当前操作。',
    validation: validation('ready_for_final', {ready: true, route: 'real_task_acceptance'}),
    decisions: [{stage: 'delivery', id: 'decision-final-1', decision: 'approve',
      note: '初审通过', created_at: 2_000_000_100}],
  }),
  material('blockedfinal', {
    candidate_status: 'pending_final_review', candidate_action: 'view',
    validation: validation('trial_failed', {ready: false, reasons: ['真实执行或独立双审未通过']}),
  }),
  material('stale', {
    candidate_status: 'stale', candidate_action: 'view', review_type: 'reuse_change',
    candidate_action_reason: '可在复用改动原卡查看版本变化及当前操作。',
  }),
  material(null, {
    candidate_id: null, candidate_status: null, candidate_action: null,
    same_version: false, candidate_sha256: SHA,
    candidate_action_reason: '暂无可定位的原卡。可打开审查任务查看该轮回执。',
    verdicts: [{reviewer_id: 'AGY-Flash', verdict: 'NEEDS_INFO', score: null}],
    validation: validation('awaiting_trial'),
  }),
  material('oldbody', {
    candidate_status: 'delivery_approved', candidate_action: null, same_version: false,
    candidate_sha256: OLD_SHA,
    candidate_action_reason: '这份材料对应的正文版本与原卡当前版本不同。可打开审查任务查看当时的回执。',
  }),
  material('unknown', {
    candidate_status: 'delivery_approved', candidate_action: 'view',
    validation: {available: false, state: null, ready: false, kind: null, route: null, reasons: []},
  }),
  // 同候选多哈希：当前版本与旧版本同组，按钮/文案/回执须绑当前同一版本。
  material('multihash', {
    candidate_status: 'delivery_approved', candidate_action: 'view',
    validation: validation('ready_for_final', {ready: true, route: 'combined'}),
  }),
  material('multihash', {
    packet_id: 'packet-multihash-old', request_id: 'request-multihash-old',
    candidate_sha256: OLD_SHA, same_version: false, candidate_action: null,
    plan_revision: 0, ack_at: 1_900_000_000, current: false, request_state: 'stale',
    verdicts: [{reviewer_id: 'AGY-Flash', verdict: 'FAIL', score: 3}],
    validation: validation('ready_for_final', {ready: true, route: 'combined'}),
  }),
];

class Element {
  constructor(tagName = 'div') {
    this.tagName = tagName;
    this.dataset = {};
    this.attributes = {};
    this.style = {};
    this.listeners = new Map();
    this.children = [];
    this.parent = null;
    this._text = '';
    this.hidden = false;
    this.open = false;
    this.className = '';
  }
  get textContent() {
    if (this.children.length) return this.children.map(child => child.textContent).join('');
    return this._text;
  }
  set textContent(value) {
    this._text = String(value ?? '');
    for (const child of this.children) child.parent = null;
    this.children = [];
  }
  append(...nodes) {
    for (const node of nodes) { node.parent = this; this.children.push(node); }
  }
  prepend(...nodes) {
    for (const node of nodes.reverse()) { node.parent = this; this.children.unshift(node); }
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parent = null;
    this.children = [];
    this.append(...nodes);
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  addEventListener(name, fn) {
    const list = this.listeners.get(name) || [];
    list.push(fn);
    this.listeners.set(name, list);
  }
  focus() {}
  remove() {}
  contains(node) {
    if (!node) return false;
    if (node === this) return true;
    return this.children.some(child => child.contains(node));
  }
  closest(selector) {
    let node = this;
    while (node) {
      if (selector === '[data-material-row]' && Object.hasOwn(node.dataset, 'materialRow')) return node;
      node = node.parent;
    }
    return null;
  }
  querySelectorAll(selector) {
    const out = [];
    const walk = node => {
      for (const child of node.children) {
        if (matches(child, selector)) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || new Element(); }
}

function matches(node, selector) {
  if (selector === 'details') return node.tagName === 'details';
  if (selector === 'details[open]') return node.tagName === 'details' && node.open === true;
  if (selector === '[data-material-focus]') return Object.hasOwn(node.dataset, 'materialFocus');
  return node.tagName === selector;
}

async function hydrate(materials = MATERIALS, context = null) {
  const parent = new Element('div');
  const byId = {viewReview: parent, rcRefresh: new Element('button')};
  const document = {
    activeElement: null,
    hidden: false,
    getElementById: id => byId[id] || new Element(),
    createElement: tag => new Element(tag),
    createTextNode: text => {
      const node = new Element('#text');
      node._text = String(text);
      return node;
    },
    addEventListener: () => {},
  };
  const sandbox = {
    document,
    fetch: async url => {
      assert.equal(url, '/api/open-review/materials');
      return {ok: true, json: async () => ({ok: true, materials, ...context})};
    },
    setInterval: () => 1,
    MutationObserver: class { observe() {} },
  };
  vm.runInNewContext(SRC, sandbox, {filename: SCRIPT});
  for (let i = 0; i < 24; i++) await Promise.resolve();
  return context ? parent : parent.querySelectorAll('article');
}

function rowFor(rows, id) {
  const needle = id === null ? 'null' : '"' + id + '"';
  return rows.find(row => row.dataset.materialRow && row.dataset.materialRow.includes(needle));
}

function rowText(row) { return row.textContent; }

function rowLinks(row) {
  const links = [];
  const walk = node => {
    if (node.tagName === 'a') links.push(node);
    node.children.forEach(walk);
  };
  walk(row);
  return links;
}

test('awaiting_trial / trial_running / validation_paused / basis-confirmation render as four distinct states', async () => {
  const rows = await hydrate();
  assert.equal(rows.length, MATERIALS.length - 1); // two multihash packets share one row
  const expectations = [
    ['pending', '下一步 · 待初审 · 你', null],
    ['approved', '下一步 · 待用户确认依据 · 你', '真实任务证据路线'],
    ['awaiting', '下一步 · 待关联 / 待启动 · 审查节点', '已用 0 轮、关联任务 0 项'],
    ['verifying', '下一步 · 验证中 · 审查节点', '隔离沙箱路线'],
    ['paused', '下一步 · 已暂停 · 审查节点 / 你', '网关 503'],
    ['final', '下一步 · 具备终审条件 · 你', null],
    ['blockedfinal', '下一步 · 验证受阻 · 你', 'trial_failed'],
    ['stale', '下一步 · 已过期 · 版本变化 · 你', null],
    [null, '下一步 · 缺材料 · 你', '需补材料'],
    ['oldbody', '下一步 · 旧版材料 · 你', null],
    ['unknown', '下一步 · 核对原卡 · 你', '本页不作推断'],
  ];
  for (const [id, headline, detail] of expectations) {
    const row = rowFor(rows, id);
    assert.ok(row, 'missing row for ' + id);
    const text = rowText(row);
    assert.ok(text.includes(headline), id + ' lacks headline: ' + text.slice(0, 200));
    if (detail) assert.ok(text.includes(detail), id + ' lacks detail: ' + text.slice(0, 200));
  }
  const awaiting = rowText(rowFor(rows, 'awaiting'));
  assert.ok(awaiting.includes('尚未关联或启动隔离验证任务') && awaiting.includes('本页不视为验证中'));
  assert.ok(!awaiting.includes('下一步 · 验证中'), 'awaiting_trial must not be labelled verification');
  const paused = rowText(rowFor(rows, 'paused'));
  assert.ok(paused.includes('验证已暂停') && paused.includes('网关 503'));
  assert.ok(!paused.includes('下一步 · 验证中'), 'validation_paused must not be labelled verification');
  const confirming = rowText(rowFor(rows, 'approved'));
  assert.ok(confirming.includes('待你确认') && confirming.includes('本页不视为可终审或待关联'));
  assert.ok(!confirming.includes('下一步 · 待关联'), 'basis confirmation must not be mixed with pending linkage');
  const verifying = rowText(rowFor(rows, 'verifying'));
  assert.ok(verifying.includes('本页不视为可终审'));
  const blocked = rowText(rowFor(rows, 'blockedfinal'));
  assert.ok(!blocked.includes('下一步 · 可终审') && !blocked.includes('具备终审条件'),
    'blocked pending_final_review must not be presented as ready for final');
  assert.ok(rowText(rowFor(rows, 'final')).includes('通过后才会发布经验'));
});

test('buttons follow the authoritative action and never expose a direct decision', async () => {
  const rows = await hydrate();
  const cases = [
    ['pending', '进入原卡裁决', '&focus=decisions', SHA],
    ['approved', '查看原卡确认入口', '&focus=decisions', SHA],
    ['awaiting', '查看原卡验证入口', '&focus=decisions', SHA],
    ['verifying', '查看原卡验证进度', '&focus=decisions', SHA],
    ['paused', '查看原卡暂停原因', '&focus=decisions', SHA],
    ['final', '查看原卡终审操作', '&focus=decisions', SHA],
    ['blockedfinal', '查看原卡阻塞原因', '&focus=decisions', SHA],
    ['stale', '查看原卡可用操作', '&focus=decisions', SHA],
  ];
  for (const [id, label, focus, sha] of cases) {
    const links = rowLinks(rowFor(rows, id));
    const primary = links.find(link => link.className.includes('primary'));
    assert.ok(primary, id + ' has no primary original-card button');
    assert.equal(primary.textContent, label);
    assert.ok(primary.href.includes('/?candidate=' + encodeURIComponent(id)));
    assert.ok(primary.href.includes('&sha=' + sha));
    assert.ok(primary.href.includes(focus));
  }
  const unknownLinks = rowLinks(rowFor(rows, 'unknown'));
  assert.ok(!unknownLinks.some(link => link.className.includes('primary')),
    'unknown validation state must not primary an action');
  assert.ok(unknownLinks.some(link => link.href.includes('&focus=candidate')));
  for (const id of [null, 'oldbody']) {
    assert.ok(!rowLinks(rowFor(rows, id)).some(link => link.href.startsWith('/?candidate=')),
      id + ' must not offer an original-card action');
  }
  for (const row of rows) {
    const text = rowText(row);
    assert.ok(text.includes('查看任务卡与回执'), 'row lost its evidence link');
    assert.ok(!text.includes('初审通过并发布') && !text.includes('确认提交'),
      'materials page must not expose a direct approval action');
  }
});

test('same candidate with multiple hashes binds button, text and receipt to the current version only', async () => {
  const rows = await hydrate();
  const row = rowFor(rows, 'multihash');
  const links = rowLinks(row);
  const primary = links.filter(link => link.className.includes('primary'));
  assert.equal(primary.length, 1, 'multi-hash group must show exactly one primary button');
  assert.ok(primary[0].href.includes('&sha=' + SHA), 'primary button must bind the current hash');
  assert.ok(!primary[0].href.includes(OLD_SHA), 'primary button must not bind an old hash');
  const text = rowText(row);
  assert.ok(text.includes('下一步 · 具备终审条件 · 你'), 'next-step text must follow the current version');
  assert.ok(text.includes('真实任务证据 + 隔离沙箱路线'), 'real/combined route distinction must be preserved');
  const receipt = text.slice(text.indexOf('双审回执'), text.indexOf('查看任务卡与回执'));
  assert.ok(receipt.includes('AGY-Flash 通过 8 分'), 'top receipt must be the current version receipt');
  assert.ok(!receipt.includes('未通过'), 'top receipt must not show an old-version FAIL');
  assert.ok(text.includes('bbbbbbbb'), 'old-version fingerprint must remain visible');
  assert.ok(text.includes('AGY-Flash 未通过 3 分'), 'old-version receipt must remain in history');
});

test('complete review evidence stays visible: packets, decisions and request link are retained', async () => {
  const rows = await hydrate();
  const finalRow = rowFor(rows, 'final');
  assert.equal(finalRow.querySelectorAll('details').length, 1);
  const text = rowText(finalRow);
  assert.ok(text.includes('材料与裁决记录（1 份材料）'));
  assert.ok(text.includes('初审通过'), 'initial decision note must remain in the history');
  assert.ok(text.includes('第 1 版任务卡'), 'packet revision must remain in the history');
  assert.ok(rowLinks(finalRow).some(link => link.href.includes('/open-review?request=')),
    'request evidence link must remain');
});

test('v1.6.39 UI regressions: closed folding, filter switching, read-only closed view, and reviewer name fallback', async () => {
  const mixed = [
    material('open_mine', {
      verdicts: [
        {reviewer_id: '42024917-1234-5678-90ab-abcdef123456', reviewer_name: 'DSH', verdict: 'PASS', score: 9},
        {reviewer_id: '99887766-1234-5678-90ab-abcdef123456', verdict: 'PASS', score: 8},
      ],
    }),
    material('closed_retired', {candidate_status: 'retired', candidate_action: 'view'}),
    material('closed_published', {candidate_status: 'published', candidate_action: 'view'}),
    material('closed_final_rejected', {candidate_status: 'final_rejected', candidate_action: 'view'}),
  ];
  const parent = new Element('div');
  const byId = {viewReview: parent, rcRefresh: new Element('button')};
  const document = {
    activeElement: null,
    hidden: false,
    getElementById: id => byId[id] || new Element(),
    createElement: tag => new Element(tag),
    createTextNode: text => {
      const node = new Element('#text');
      node._text = String(text);
      return node;
    },
    addEventListener: () => {},
  };
  const sandbox = {
    document,
    fetch: async url => {
      assert.equal(url, '/api/open-review/materials');
      return {ok: true, json: async () => ({ok: true, materials: mixed, without_materials: [], cards_with_history_only: []})};
    },
    setInterval: () => 1,
    MutationObserver: class { observe() {} },
  };
  vm.runInNewContext(SRC, sandbox, {filename: SCRIPT});
  for (let i = 0; i < 24; i++) await Promise.resolve();

  // Default "all" view collapses closed items into a folded <details> section.
  const closedSection = parent.querySelectorAll('details').find(
    d => d.dataset.materialGroup === 'closed'
  );
  assert.ok(closedSection, 'closed items must be grouped into folded closed section');
  assert.equal(closedSection.open, false, 'closed section must default to collapsed');
  const closedArticles = closedSection.querySelectorAll('article');
  assert.equal(closedArticles.length, 3, 'retired/published/final_rejected must all fold into closed');
  for (const card of closedArticles) {
    assert.ok(!rowLinks(card).some(link => link.className.includes('primary')),
      'closed items must remain strictly read-only without primary decision button');
  }

  // Readable reviewer_name preferred; unknown long UUID falls back to short prefix.
  const openRow = rowFor(parent.querySelectorAll('article'), 'open_mine');
  assert.ok(openRow, 'open_mine row missing');
  const openText = rowText(openRow);
  assert.ok(openText.includes('DSH 通过 9 分'), 'must render readable reviewer_name');
  assert.ok(openText.includes('99887766… 通过 8 分'), 'unknown long UUID must truncate to short fallback');

  // Filter buttons switch visible buckets cleanly.
  const buttons = parent.querySelectorAll('button');
  const closedFilter = buttons.find(b => b.textContent.startsWith('已办结历史'));
  const mineFilter = buttons.find(b => b.textContent.startsWith('待我处理'));
  assert.ok(closedFilter && mineFilter, 'filter buttons must be rendered');
  for (const fn of (closedFilter.listeners.get('click') || [])) fn();
  assert.equal(parent.querySelectorAll('article').length, 3, 'closed filter shows 3 closed rows');
  for (const fn of (mineFilter.listeners.get('click') || [])) fn();
  assert.equal(parent.querySelectorAll('article').length, 1, 'mine filter shows 1 actionable row');
});

test('历史重验进入待验证且只指向同版原卡，无合格摘要或编号不生成跳转', async () => {
  const recheck = {candidate_id: 'again', candidate_status: 'revalidation_required', candidate_sha256: SHA};
  const parent = await hydrate([], {cards_with_history_only: [
    recheck, {...recheck, candidate_id:'invalid', candidate_sha256:'bad'},
    {...recheck, candidate_id:''}, {...recheck, candidate_id:'closed', candidate_status:'retired'}
  ]});
  const waiting = parent.querySelectorAll('button').find(b => b.textContent.startsWith('待验证'));
  for (const fn of waiting.listeners.get('click') || []) fn();
  assert.match(parent.textContent, /审查节点需重新验证/);
  const links = rowLinks(parent).filter(a => a.href?.includes('candidate='));
  assert.deepEqual(links.map(a=>a.href), ['/?candidate=again&sha='+SHA+'&focus=candidate#review']);
  assert.ok(!parent.textContent.includes('原卡提醒 · closed'));
});
