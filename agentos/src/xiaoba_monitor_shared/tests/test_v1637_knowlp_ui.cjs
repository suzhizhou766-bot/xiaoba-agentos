const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const page = fs.readFileSync(path.join(__dirname, '../xiaoba-monitor.html'), 'utf8');
const opsBlock = page.slice(page.indexOf('function opsUnavailableText('), page.indexOf('function renderAll('));

function makeContext() {
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const context = vm.createContext({esc});
  vm.runInContext(opsBlock, context);
  return context;
}

test('opsKnowlpHtml distinguishes unavailable, empty, and populated telemetry with XSS escaping', () => {
  const ctx = makeContext();

  const unavailable = ctx.opsKnowlpHtml({available: false, problems: ['KnowLP 轨迹路径拒绝软链接']});
  assert.match(unavailable, /op-crit/);
  assert.match(unavailable, /软链接/);

  const empty = ctx.opsKnowlpHtml({available: true, total: 0, topHits: [], zeroHitQueries: [], callers: [], problems: []});
  assert.match(empty, /暂无 KnowLP 检索轨迹记录/);

  const populated = ctx.opsKnowlpHtml({
    available: true,
    total: 5,
    lastQueryAt: '2026-12-20 22:30:00',
    topHits: [{title: '音调<script>规范', count: 3}],
    zeroHitQueries: [{query: '盲区"词', count: 2}],
    callers: [{caller: 'agentos', count: 4}, {caller: 'mcp', count: 1}],
    problems: ['已隔离 1 条损坏的 KnowLP 轨迹行'],
  });
  assert.match(populated, /累计检索 5 次/);
  assert.match(populated, /2026-12-20 22:30:00/);
  assert.match(populated, /agentos\(4\)/);
  assert.match(populated, /音调&lt;script&gt;规范/);
  assert.match(populated, /盲区&quot;词/);
  assert.match(populated, /已隔离 1 条损坏的 KnowLP 轨迹行/);
  assert.doesNotMatch(populated, /<script>/);
});
