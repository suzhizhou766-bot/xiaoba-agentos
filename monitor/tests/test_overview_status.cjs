const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const page = fs.readFileSync(path.join(__dirname, '../xiaoba-monitor.html'), 'utf8');
const counters = page.slice(page.indexOf('const HIST ='), page.indexOf('// 拓扑\n'));
const connection = page.slice(page.indexOf('function setConn('), page.indexOf('function onData('));

test('overview uses current projections and clears counts when they are unavailable', () => {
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
    document, getComputedStyle: () => ({getPropertyValue: () => ''}), renderOps: () => {}, window: {},
  });
  vm.runInContext(`${counters}\n${connection}`, context);
  function render(pool, queue) {
    context.snapshot = {
      nodeHealth: pool, reviewQueue: queue, metrics: {healthyAgents: 2, pendingReview: 0},
    };
    vm.runInContext('ingest(snapshot); renderKpis()', context);
  }
  function values() {
    return ['poolReady', 'reviewQueueSize'].map(key => getElementById(`kpi-${key}`).value.textContent);
  }
  render({source: 'agent_pool', available: true, ready: 5, enabled: 5}, {online: true, pending: 25});
  assert.deepEqual(values(), ['5 / 5', '25']);
  render({source: 'agent_pool', available: true, ready: 0, enabled: 0}, {online: true, pending: 0});
  assert.deepEqual(values(), ['0 / 0', '0']);
  render({source: 'agent_pool', available: true, ready: 1, enabled: 3}, {online: true, pending: 4});
  assert.deepEqual(values(), ['1 / 3', '4']);
  render({source: 'unavailable', available: false, ready: null, enabled: null}, {online: false, pending: 0});
  assert.deepEqual(values(), ['—', '—']);
  render(undefined, undefined);
  assert.deepEqual(values(), ['—', '—']);
  render({source: 'agent_pool', available: true, ready: 5, enabled: 5}, {online: true, pending: 25});
  vm.runInContext('setConn("down", "状态服务不可达")', context);
  assert.deepEqual(values(), ['—', '—']);
});
