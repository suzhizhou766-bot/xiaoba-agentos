'use strict';
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const assert = require('node:assert/strict');

// Test the same code in the source layout and its packaged projection.
const roots = ['../../development/review-ingress/xiaoba_review', '../../xiaoba_review'];
function block(file, from, to) {
  const script = fs.readFileSync(roots.map(root=>path.join(__dirname,root,file)).find(p=>fs.existsSync(p)), 'utf8');
  const start = script.indexOf(from), end = script.indexOf(to, start);
  assert.ok(start>=0 && end>start);
  return script.slice(start,end);
}
const topology = block('agent-pool-native.js', '    const retest =', '    for(const node of nodes){');
const detail = block('agent-pool.js', "    const retestHint =", "    el('p','运行资格");
const make = (reason, name='fixture', enabled=true) => ({
  name, enabled, readiness:{ready:false,reason:'test_required',retest_reason:reason},
});

test('节点卡区分上次登录失败、配置改变和执行器更新，只列出有对应失效证据的开启节点', () => {
  const nodes = [make('runner_changed','one'), make('spec_changed','two'),
                 make('login_check_required','three'), make('runner_changed','four',false),make(undefined)];
  const banners = [];
  const labels = vm.runInNewContext(topology+'\nnodes.map(qualification)', {
    nodes, column:{}, element(tag,text) {banners.push(text); return {};}
  });
  assert.equal(banners.length,1);
  assert.match(banners[0],/可能消耗额度.*one/);
  assert.doesNotMatch(banners[0],/two|three|four/);
  assert.deepEqual(Array.from(labels), ['执行器变化 · 需重测', '设置变化 · 需重测',
    '上次测试提示核对登录', '已关闭', '待测试 / 需接线']);
});

test('详情页提示先核实登录，不把过期提示套到已就绪节点', () => {
  const hint = readiness=>vm.runInNewContext(detail+'\nretestHint', {readiness});
  assert.match(hint(make('login_check_required').readiness), /上次测试报告登录问题.*本人/);
  assert.match(hint(make('runner_changed').readiness), /执行器.*可能消耗/);
  assert.match(hint(make('spec_changed').readiness), /调用设置/);
  assert.equal(hint({ready:true,reason:'tested',retest_reason:'runner_changed'}), false);
});

test('关闭的终端节点不显示可协作，有遗留等待时保留提示', () => {
  const job={status:'waiting_user_agent'};
  const nodes=[false,true].flatMap(enabled=>[[],[job]].map(tmux_jobs=>({interface:'tmux',enabled,tmux_jobs})));
  const labels=vm.runInNewContext(topology+'\nnodes.map(qualification)',{nodes});
  assert.deepEqual(Array.from(labels), ['已关闭','已关闭 · 等待用户/Agent','用户在场 · 仅协作','等待用户/Agent']);
});
