'use strict';

// 独立验收用例（第三项 · 前端）——双审材料「下一步由谁处理」、对应原卡操作、旧版本阻断。
// 只读取真实 native-center.js 的实现片段到 VM 中验证，不修改实现、不启动服务。
//
// 验收口径（本次派单 + 主控复核口径）：
//   待初审 / 待关联或启动 / 验证中 / 已暂停及原因 / 待用户确认依据 / 可终审 各步分别显示；
//   按钮必须落到对应原卡操作；旧版本（旧哈希）材料不得触发新版裁决。
//
// 运行：node --test development/review-ingress/tests/test_indep_accept_item3_materials.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SCRIPT = path.join(__dirname, '..', 'xiaoba_review', 'native-center.js');
const SRC = fs.readFileSync(SCRIPT, 'utf8');
const SHA = 'b'.repeat(64);
const OLD_SHA = 'c'.repeat(64);

const start = SRC.indexOf('const reviewTypes = {');
const end = SRC.indexOf('function render(materials) {');
assert.ok(start > 0 && end > start, 'native-center.js must expose the pure render block');

function makeNode(tag) {
  return {
    tagName: String(tag || '').toUpperCase(),
    textContent: '', href: '', className: '', style: {}, dataset: {}, children: [],
    setAttribute(name, value) { this[name] = value; },
    append(...nodes) { this.children.push(...nodes); },
  };
}

function fakeDocument() {
  return {
    createElement: tag => makeNode(tag),
    createTextNode: text => ({nodeType: 3, textContent: String(text), children: []}),
  };
}

function load() {
  const sandbox = {document: fakeDocument()};
  vm.createContext(sandbox);
  vm.runInContext(
    'const parent = {prepend() {}};\n' + SRC.slice(start, end)
    + '\nthis.__nextStep = nextStep; this.__originalCardLink = originalCardLink;'
    + ' this.__renderGroup = renderGroup; this.__validationStep = validationStep;\n',
    sandbox, {filename: SCRIPT});
  return {
    nextStep: sandbox.__nextStep,
    originalCardLink: sandbox.__originalCardLink,
    renderGroup: sandbox.__renderGroup,
    validationStep: sandbox.__validationStep,
  };
}

function walk(node, out = []) {
  if (!node || typeof node !== 'object') return out;
  out.push(node);
  for (const child of node.children || []) walk(child, out);
  return out;
}

function textOf(node) {
  return walk(node).map(item => item.textContent || '').join(' ');
}

function validation(state, extra = {}) {
  return Object.assign({available: true, state}, extra);
}

function packet(extra = {}) {
  return Object.assign({
    packet_id: 'PKT-1', request_id: 'REQ-1', candidate_id: 'CAND-1',
    candidate_status: 'pending_delivery_review', candidate_sha256: SHA,
    same_version: true, candidate_action: 'review',
    candidate_action_reason: '进入原卡可核对正文，并按当前状态作出裁决。',
    review_type: 'new_experience', plan_revision: 1, ack_at: 1794000000,
    verdicts: [
      {reviewer_id: 'AGY', verdict: 'PASS', score: 8},
      {reviewer_id: 'DSH', verdict: 'PASS', score: 8},
    ],
    decisions: [],
    validation: validation('awaiting_trial', {rounds_used: 0, trial_count: 0}),
  }, extra);
}

function approved(extra = {}) {
  return packet(Object.assign({
    candidate_status: 'delivery_approved', candidate_action: 'view',
  }, extra));
}

test('待初审：下一步由你处理，按钮进入原卡裁决', () => {
  const {nextStep, originalCardLink} = load();
  const step = nextStep(packet());
  assert.equal(step.label, '待初审');
  assert.equal(step.actor, '你');
  assert.equal(step.actionable, true);
  assert.equal(step.button, '进入原卡裁决');
  const anchor = originalCardLink(packet(), 'focus', true);
  assert.ok(anchor);
  assert.equal(anchor.textContent, '进入原卡裁决');
  assert.ok(anchor.href.includes('&focus=decisions'));
  assert.ok(anchor.href.endsWith('#review'));
  assert.ok(String(anchor.className).includes('primary'));
});

test('待关联 / 待启动：已用 0 轮、关联 0 项，不得显示为验证中', () => {
  const {nextStep} = load();
  const step = nextStep(approved({
    validation: validation('awaiting_trial', {rounds_used: 0, trial_count: 0}),
  }));
  assert.equal(step.label, '待关联 / 待启动');
  assert.equal(step.actor, '审查节点');
  assert.equal(step.actionable, true);
  assert.equal(step.button, '查看原卡验证入口');
  assert.match(step.text, /已用 0 轮、关联任务 0 项/);
  assert.match(step.text, /本页不视为验证中/);
});

test('验证中：隔离验证执行中，不得显示为可终审', () => {
  const {nextStep} = load();
  const step = nextStep(approved({validation: validation('trial_running', {route: 'sandbox'})}));
  assert.equal(step.label, '验证中');
  assert.equal(step.actor, '审查节点');
  assert.equal(step.button, '查看原卡验证进度');
  assert.match(step.text, /本页不视为可终审/);
});

test('已暂停及原因：必须带出暂停原因', () => {
  const {nextStep} = load();
  const step = nextStep(approved({
    validation: validation('validation_paused', {reasons: ['隔离验证任务超时，等待重跑']}),
  }));
  assert.equal(step.label, '已暂停');
  assert.equal(step.button, '查看原卡暂停原因');
  assert.match(step.text, /原因：隔离验证任务超时，等待重跑/);
  assert.match(step.text, /恢复前不能当作验证通过或验证中/);

  const noReason = nextStep(approved({validation: validation('validation_paused', {reasons: []})}));
  assert.equal(noReason.label, '已暂停');
  assert.match(noReason.text, /请到原卡查看暂停原因/);
});

test('待用户确认依据：既不是可终审也不是待关联', () => {
  const {nextStep} = load();
  const step = nextStep(approved({
    validation: validation('validation_basis_confirmation_required', {route: 'combined'}),
  }));
  assert.equal(step.label, '待用户确认依据');
  assert.equal(step.actor, '你');
  assert.equal(step.button, '查看原卡确认入口');
  assert.match(step.text, /本页不视为可终审或待关联/);
});

test('可终审：验证通过与人工裁决两条路线分别给出终审入口', () => {
  const {nextStep} = load();
  const ready = nextStep(approved({
    candidate_status: 'pending_final_review',
    validation: validation('ready_for_final', {ready: true, route: 'real_task_acceptance'}),
  }));
  assert.equal(ready.label, '具备终审条件');
  assert.equal(ready.actor, '你');
  assert.equal(ready.button, '查看原卡终审操作');
  assert.equal(ready.actionable, true);

  const manual = nextStep(approved({
    candidate_status: 'pending_final_review',
    validation: validation('not_required', {ready: true, kind: 'rule'}),
  }));
  assert.equal(manual.label, '可终审 · 人工裁决');
  assert.equal(manual.button, '查看原卡终审操作');

  const blocked = nextStep(approved({
    candidate_status: 'pending_final_review',
    validation: validation('trial_running'),
  }));
  assert.notEqual(blocked.label, '具备终审条件');
  assert.notEqual(blocked.label, '可终审 · 人工裁决');
});

test('验证状态不可靠时不推断阶段', () => {
  const {nextStep} = load();
  for (const bad of [{available: false}, {available: true, state: null}, null]) {
    const step = nextStep(approved({validation: bad}));
    assert.equal(step.label, '核对原卡');
    assert.equal(step.actionable, false);
    assert.match(step.text, /没有可靠的验证状态|不作推断/);
  }
});

test('旧版本阻断：旧哈希材料不给裁决动作，也不给原卡跳转', () => {
  const {nextStep, originalCardLink} = load();
  const stale = approved({candidate_sha256: OLD_SHA, same_version: false});
  const step = nextStep(stale);
  assert.equal(step.label, '旧版材料');
  assert.equal(step.actionable, false);
  assert.equal(step.button, null);
  assert.match(step.text, /旧版正文/);
  assert.match(step.text, /不能据此裁决当前正文/);
  assert.equal(originalCardLink(stale, 'focus', true), null);
});

test('旧版本阻断：同一候选多哈希时，主按钮与下一步只认同版材料', () => {
  const {renderGroup} = load();
  const current = approved({packet_id: 'PKT-NEW'});
  const stale = approved({packet_id: 'PKT-OLD', candidate_sha256: OLD_SHA, same_version: false});
  const row = renderGroup([stale, current], 'G1');
  const nodes = walk(row);
  const next = nodes.find(node => node.dataset && node.dataset.materialNext === 'G1');
  assert.ok(next, '必须渲染下一步区块');
  assert.match(textOf(next), /下一步 · 待关联 \/ 待启动 · 审查节点/);
  const anchors = nodes.filter(node => node.tagName === 'A');
  const original = anchors.filter(node => String(node.href).startsWith('/?candidate='));
  assert.ok(original.length >= 1, '同版材料必须能拿到原卡入口');
  assert.ok(original.every(node => node.href.includes('&sha=' + SHA)),
    '任何原卡入口都不得指向旧哈希');
  assert.ok(!original.some(node => String(node.href).includes(OLD_SHA)),
    '旧哈希材料不得生成原卡入口');
  const primary = original.filter(node => String(node.className).includes('primary'));
  assert.equal(primary.length, 1, '主按钮只能有一枚，且必须落在同版材料上');
  assert.match(textOf(row), /旧版材料/);
});

test('原卡跳转落到对应操作：可裁决阶段 focus=decisions，办结阶段 focus=candidate', () => {
  const {originalCardLink} = load();
  const actionable = originalCardLink(packet(), 'f1', true);
  assert.ok(actionable.href.includes('&focus=decisions'));
  assert.ok(String(actionable.className).includes('primary'));

  const closed = originalCardLink(approved({candidate_status: 'published'}), 'f2', true);
  assert.ok(closed);
  assert.ok(closed.href.includes('&focus=candidate'));
  assert.ok(!String(closed.className).includes('primary'));
});

test('缺正文版本或无原卡：不生成原卡跳转，且不可裁决', () => {
  const {nextStep, originalCardLink} = load();
  for (const bad of [
    approved({candidate_sha256: 'not-a-sha'}),
    packet({candidate_id: null, candidate_status: null, candidate_action: 'view'}),
  ]) {
    assert.equal(nextStep(bad).actionable, false);
    assert.equal(originalCardLink(bad, 'f'), null);
  }
});

test('需补材料结论：缺材料分支要带出「需补材料」', () => {
  const {nextStep} = load();
  const step = nextStep(packet({
    candidate_id: null, candidate_status: null, candidate_action: 'view',
    verdicts: [{reviewer_id: 'DSH', verdict: 'NEEDS_INFO', score: null}],
  }));
  assert.equal(step.label, '缺材料');
  assert.equal(step.button, null);
  assert.match(step.text, /需补材料/);
});

test('跨版本不串卡：验证已就绪的旧版材料仍然不可裁决，也不给原卡入口', () => {
  const {nextStep, originalCardLink, renderGroup} = load();
  const readyValidation = validation('ready_for_final', {ready: true, route: 'real_task_acceptance'});
  const stale = approved({candidate_sha256: OLD_SHA, same_version: false, validation: readyValidation});
  const step = nextStep(stale);
  assert.equal(step.label, '旧版材料');
  assert.equal(step.actionable, false);
  assert.equal(step.button, null);
  assert.equal(originalCardLink(stale, 'focus', true), null,
    '旧版材料即使原卡验证已就绪，也不得拿到任何原卡入口');

  const current = approved({packet_id: 'PKT-NEW', validation: readyValidation});
  const row = renderGroup([stale, current], 'G2');
  const nodes = walk(row);
  const next = nodes.find(node => node.dataset && node.dataset.materialNext === 'G2');
  assert.ok(next, '必须渲染下一步区块');
  assert.match(textOf(next), /下一步 · 具备终审条件 · 你/);
  const anchors = nodes.filter(node => node.tagName === 'A' && String(node.href).startsWith('/?candidate='));
  assert.ok(anchors.length >= 1);
  assert.ok(anchors.every(node => node.href.includes('&sha=' + SHA)), '原卡入口只能指向当前哈希');
  assert.ok(!anchors.some(node => String(node.href).includes(OLD_SHA)));
  assert.equal(anchors.filter(node => String(node.className).includes('primary')).length, 1);
});

test('后台状态契约：任何后台状态都不得被误分类为验证中或可终审', () => {
  const {validationStep} = load();
  const backendSources = [
    path.join(__dirname, '..', '..', '..', 'development', 'integrated-candidate',
      'src', 'xiaoba_agentos', 'experience_workflow.py'),
    path.join(__dirname, '..', '..', '..', 'development', 'integrated-candidate',
      'src', 'xiaoba_agentos', 'experience_loop.py'),
  ];
  const source = backendSources.map(file => fs.readFileSync(file, 'utf8')).join('\n');
  const states = new Set();
  for (const match of source.matchAll(/"state":\s*"([a-z_]+)"/g)) states.add(match[1]);
  for (const match of source.matchAll(/state="([a-z_]+)"/g)) states.add(match[1]);
  if (source.includes('"not_required"')) states.add('not_required');
  assert.ok(states.size >= 20, '必须从后台源码枚举出全部验证状态，实际 ' + states.size);

  const finalLabels = ['具备终审条件', '可终审 · 人工裁决'];
  for (const state of states) {
    const base = {available: true, state, required: true, kind: 'method', reasons: [], checks: []};
    const unready = validationStep(Object.assign({}, base, {ready: false}));
    assert.ok(unready.label && unready.actor && typeof unready.actionable === 'boolean' && unready.text,
      state + ' 必须给出完整下一步结构');
    assert.ok(!finalLabels.includes(unready.label), state + ' 未就绪时不得显示为可终审');
    if (state !== 'trial_running') {
      assert.notEqual(unready.label, '验证中', state + ' 不得被误分类为验证中');
    }
    const ready = validationStep(Object.assign({}, base, {ready: true}));
    if (state === 'ready_for_final') {
      assert.equal(ready.label, '具备终审条件');
    } else if (state === 'not_required' || state === 'legacy_manual') {
      assert.equal(ready.label, '可终审 · 人工裁决');
    } else {
      assert.ok(!finalLabels.includes(ready.label), state + ' 不得因 ready 标志显示为可终审');
    }
  }

  // 后台语义锚点：待关联不是验证中，暂停必须带原因，依据确认既非可终审也非待关联
  assert.equal(validationStep(validation('awaiting_trial', {rounds_used: 0, trial_count: 0})).label,
    '待关联 / 待启动');
  assert.equal(validationStep(validation('trial_running')).label, '验证中');
  const paused = validationStep(validation('validation_paused', {reasons: ['外部环境异常待恢复']}));
  assert.equal(paused.label, '已暂停');
  assert.match(paused.text, /原因：外部环境异常待恢复/);
  assert.equal(validationStep(validation('validation_basis_confirmation_required')).label, '待用户确认依据');
});
