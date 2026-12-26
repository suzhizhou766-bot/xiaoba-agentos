'use strict';
const test = require('node:test'), assert = require('node:assert/strict');
const {inline,js,css} = require('../tools/inline-glass.cjs');
const html = require('node:fs').readFileSync(require('node:path').join(__dirname,'../xiaoba-monitor.html'),'utf8');
test('monitor keeps the embedded glass sources identical and shares the radius',()=>{
  assert.equal(inline(html),html);
  assert.match(css,/--ag-r:\s*\d+px/);
  assert.match(css,/border-radius:\s*var\(--ag-r\)/);
  assert.match(css,/--ag-curve:\s*superellipse/);
});
test('desktop rail includes both destination tabs and moves lens with the row',()=>{
  assert.match(html,/tabPool["']\s*:\s*["']tabAudit/);
  assert.match(html,/dataset\.view\s*=.{1,60}["']pool["']\s*:\s*["']audit/);
  assert.match(js,/lens\.toggleAttribute\(['"]data-ag-shift/);
  assert.match(css,/overscroll-behavior-y:\s*none/);
});
test('topology zone labels use a centered SVG anchor',()=>{
  assert.match(html,/TOPOLOGY\.zones\.forEach.{0,210}"text-anchor":"middle","dominant-baseline":"central"/);
});
