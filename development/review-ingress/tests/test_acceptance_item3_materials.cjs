'use strict';

// 独立验收用例（第三项：双审材料按阶段下一步 / 原卡跳转 / 旧哈希阻断）。
// 只读取真实 native-center.js 的实现片段到 VM 中验证，不修改实现，不启动服务。
// 派单口径：待初审 / 等待关联验证 / 验证中 / 可终审各步 + 旧哈希阻断 + 原卡跳转。
//
// 运行：node --test development/review-ingress/tests/test_acceptance_item3_materials.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const {review} = require('./_source_layout.cjs').sourceLayout(__dirname);
const SCRIPT = path.join(review, 'native-center.js');
const SRC = fs.readFileSync(SCRIPT, 'utf8');
const SHA = 'a'.repeat(64);

// 抽取纯函数区（跳过 DOM 启动与 fetch 轮询）：
//   region1 = element()..groupBy()  含 element/link/routeLabels/validationStep/nextStep
//   region2 = requestLink()..renderGroup() 含 originalCardLink（依赖 link/nextStep）
const r1s = SRC.indexOf('function element(');
const r1e = SRC.indexOf('function groupBy(');
const r2s = SRC.indexOf('function requestLink(');
const r2e = SRC.indexOf('function renderGroup(');
assert.ok(r1s > 0 && r1e > r1s && r2s > r1e && r2e > r2s,
  'native-center.js must expose element/nextStep/originalCardLink blocks');
const snippet = SRC.slice(r1s, r1e) + '\n' + SRC.slice(r2s, r2e)
  + '\nthis.__nextStep = nextStep; this.__originalCardLink = originalCardLink;\n';

function fakeDocument() {
  return {
    createElement(tag) {
      return {
        tagName: String(tag || '').toUpperCase(), textContent: '', href: '',
        style: {}, className: '', dataset: {},
        setAttribute(name, value) { this[name] = value; }, append() {},
      };
    },
  };
}

function load() {
  const sandbox = { document: fakeDocument() };
  vm.createContext(sandbox);
  vm.runInContext(snippet, sandbox, { filename: SCRIPT });
  return { nextStep: sandbox.__nextStep, originalCardLink: sandbox.__originalCardLink };
}

function validation(state, extra = {}) {
  return Object.assign({ available: true, state }, extra);
}

function packet(extra = {}) {
  return Object.assign({
    candidate_id: 'CAND-1', candidate_status: 'pending_delivery_review',
    candidate_sha256: SHA, same_version: true, candidate_action: 'review',
    candidate_action_reason: '进入原卡核对正文。',
    verdicts: [
      { reviewer_id: 'AGY-Flash', verdict: 'PASS', score: 8 },
      { reviewer_id: 'DSH', verdict: 'PASS', score: 8 },
    ],
    validation: validation('not_required'),
  }, extra);
}

function viewPacket(extra = {}) {
  return packet(Object.assign({ candidate_action: 'view', candidate_status: 'delivery_approved' }, extra));
}

test('待初审步：review 动作给出“待初审/你”并可进入原卡裁决', () => {
  const { nextStep } = load();
  const step = nextStep(packet({ candidate_action: 'review' }));
  assert.equal(step.label, '待初审');
  assert.equal(step.actor, '你');
  assert.equal(step.button, '进入原卡裁决');
  assert.equal(step.actionable, true);
  assert.match(step.text, /核对正文/);
});

test('等待关联验证步：依据待用户确认给出“待用户确认依据”，且不误称可终审/待关联', () => {
  const { nextStep } = load();
  const step = nextStep(viewPacket({
    validation: validation('validation_basis_confirmation_required', { route: 'combined' }),
  }));
  assert.match(step.label, /待用户确认依据|等待关联/);
  assert.equal(step.actionable, true);
  assert.match(step.text, /方法主张分类|核验路线|证据适用范围|关联依据/);
  assert.match(step.text, /本页不视为可终审/);
  assert.ok(!/可终审|具备终审/.test(step.label));

  const pendingLink = nextStep(viewPacket({
    validation: validation('awaiting_trial', { rounds_used: 0, trial_count: 0 }),
  }));
  assert.match(pendingLink.label, /待关联|待启动/);
  assert.equal(pendingLink.actor, '审查节点');
  assert.match(pendingLink.text, /本页不视为验证中/);
});

test('验证中步：trial_running 给出“验证中/审查节点”，不视为可终审', () => {
  const { nextStep } = load();
  const step = nextStep(viewPacket({ validation: validation('trial_running') }));
  assert.equal(step.label, '验证中');
  assert.equal(step.actor, '审查节点');
  assert.match(step.text, /验证正在执行|隔离验证/);
  assert.match(step.text, /本页不视为可终审/);
});

test('可终审步：ready_for_final 明确“具备终审条件/你”与终审按钮', () => {
  const { nextStep } = load();
  const step = nextStep(viewPacket({
    candidate_status: 'pending_final_review',
    validation: validation('ready_for_final', { ready: true, route: 'real_task_acceptance' }),
  }));
  assert.match(step.label, /终审条件/);
  assert.equal(step.actor, '你');
  assert.equal(step.button, '查看原卡终审操作');
  assert.equal(step.actionable, true);
  assert.match(step.text, /终审/);
});

test('验证状态不可靠时不推断阶段：给出“核对原卡”且不可裁决', () => {
  const { nextStep } = load();
  const step = nextStep(viewPacket({ validation: { available: false } }));
  assert.equal(step.label, '核对原卡');
  assert.equal(step.actionable, false);
  assert.match(step.text, /没有可靠的验证状态|不作推断/);
});

test('旧哈希阻断：same_version=false 不给出可裁决动作与原卡链接', () => {
  const { nextStep, originalCardLink } = load();
  const stale = packet({ same_version: false, candidate_action: 'view', candidate_status: 'delivery_approved' });
  const step = nextStep(stale);
  assert.equal(step.label, '旧版材料');
  assert.equal(step.actionable, false);
  assert.equal(step.button, null);
  assert.match(step.text, /旧版正文|不能据此裁决当前正文/);
  assert.equal(originalCardLink(stale, 'k', true), null, '旧哈希不得生成原卡跳转链接');
});

test('缺正文版本/哈希块：原卡跳转为空，且标缺材料不可裁决', () => {
  const { nextStep, originalCardLink } = load();
  for (const bad of [
    packet({ candidate_action: 'view', candidate_sha256: 'not-a-sha' }),
    packet({ candidate_id: null, candidate_action: 'view', candidate_status: null }),
  ]) {
    assert.equal(nextStep(bad).actionable, false);
    assert.equal(originalCardLink(bad, 'k'), null);
  }
});

test('原卡跳转：可裁决阶段 focus=decisions，办结阶段 focus=candidate', () => {
  const { originalCardLink } = load();
  const actionable = originalCardLink(packet({ candidate_action: 'review' }), 'focus-1', true);
  assert.ok(actionable, '待初审应有原卡链接');
  assert.equal(actionable.textContent, '进入原卡裁决');
  assert.ok(actionable.href.includes('/?candidate=' + encodeURIComponent('CAND-1')));
  assert.ok(actionable.href.includes('&sha=' + SHA));
  assert.ok(actionable.href.includes('&focus=decisions'));
  assert.ok(actionable.href.endsWith('#review'));
  assert.ok(actionable.className.includes('primary'), '可裁决阶段应为主按钮');

  const readonly = originalCardLink(
    packet({ candidate_action: 'view', candidate_status: 'published' }), 'focus-2', true);
  assert.ok(readonly, '已办结也应能查看原卡');
  assert.ok(readonly.href.includes('&focus=candidate'));
  assert.ok(!String(readonly.className).includes('primary'), '已办结不得显示为主裁决按钮');
});

test('需补材料结论：缺材料分支追加“需补材料”说明', () => {
  const { nextStep } = load();
  const step = nextStep(packet({
    candidate_id: null, candidate_status: null, candidate_action: 'view',
    verdicts: [{ reviewer_id: 'DSH', verdict: 'NEEDS_INFO', score: null }],
  }));
  assert.equal(step.label, '缺材料');
  assert.match(step.text, /需补材料/);
});
