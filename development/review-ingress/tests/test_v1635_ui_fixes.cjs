'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const MONITOR_JS = path.resolve(__dirname, '../../../monitor/monitor-review-center.js');

test('open-review page filters collaborate and occupied seats and clears stale draft on refresh', () => {
  const src = fs.readFileSync(path.join(ROOT, 'xiaoba_review/page.js'), 'utf8');
  assert.doesNotMatch(src, /prompt\(['"]已登记的新审查者身份 ID/);
  assert.match(src, /更换审查节点 1/);
  assert.match(src, /更换审查节点 2/);
  assert.match(src, /assignment_id:assignment\.id/);
  assert.match(src, /'collaborate','collaborator'/);
  assert.match(src, /原选节点已不可用或已占用/);

  const block = src.slice(src.indexOf('const manualSendTexts='), src.indexOf('function note('))
    + src.slice(src.indexOf('function render(state)'), src.indexOf('async function refresh()'));
  const labels = [], tags = [], selects = [];
  function createElement(tag) {
    tags.push(tag);
    const node = {
      tag, dataset: {}, options: [], style: {}, hidden: false, value: '', text: '',
      append(child) { if (tag === 'select' && child && child.tag === 'option') node.options.push(child); },
      appendChild(child) { if (tag === 'select' && child && child.tag === 'option') node.options.push(child); },
      replaceChildren() {}, addEventListener() {}, scrollIntoView() {},
      set textContent(v) { node.text = v; if (tag === 'button') labels.push(v); },
      get textContent() { return node.text; },
    };
    if (tag === 'select') selects.push(node);
    return node;
  }
  const elements = {};
  const ctx = vm.createContext({
    document: { createElement },
    $: id => elements[id] ??= createElement('div'),
    requestedId: 'req-1', scrolledToRequest: false, selectSources() {},
    action: (parent, label) => { labels.push(label); return createElement('button'); },
  });
  vm.runInContext(block, ctx);
  // Pre-seed stale draft pointing to a node that becomes disabled on refresh.
  vm.runInContext("replaceDrafts.set('a1', { open: true, source_id: 'n-gone', reason: 'keep reason' });", ctx);
  ctx.render({
    sources: [
      { reviewer_id: 'n1', kind: 'dsh', node: { name: 'AGY-1', model: 'H1', enabled: true, removed: false } },
      { reviewer_id: 'n2', kind: 'review', node: { name: 'DSH-2', model: 'D1', enabled: true, removed: false } },
      { reviewer_id: 'n-collab', kind: 'collaborate', node: { name: 'Collab', model: 'C0', enabled: true, removed: false } },
      { reviewer_id: 'n3', kind: 'review', node: { name: 'Codex-3', model: 'C1', enabled: true, removed: false } },
      { reviewer_id: 'n-gone', kind: 'review', node: { name: 'Gone', model: 'G1', enabled: false, removed: false } },
    ],
    requests: [{
      state: 'waiting_receipts', id: 'req-1', candidate_id: 'cand-1', revision: 1, deliveries: [], history: [],
      assignments: [
        { id: 'a1', active: true, role: 'dsh', source_id: 'n1', card: { reviewer_id: 'n1', source_ref: 's1', channel: 'backend_adapter' } },
        { id: 'a2', active: true, role: 'peer', source_id: 'n2', card: { reviewer_id: 'n2', source_ref: 's2', channel: 'backend_adapter' } },
      ],
      receipts: [],
    }],
    decision_packets: [],
  });
  assert.ok(labels.includes('更换审查节点 1'));
  assert.ok(labels.includes('更换审查节点 2'));
  assert.ok(tags.includes('select'));
  assert.equal(vm.runInContext("replaceDrafts.get('a1').source_id", ctx), '');
  assert.equal(vm.runInContext("replaceDrafts.get('a1').stale", ctx), true);
  assert.equal(selects[0].value, '');
  // Only blank placeholder + Codex-3 may appear; n1, n2 (occupied), n-collab (collaborate), n-gone (disabled) are excluded.
  assert.deepEqual(selects[0].options.map(o => o.value), ['', 'n3']);
});

test('agent-pool.js pins first-line error headline above error tail and linkifies conflict URL', () => {
  const src = fs.readFileSync(path.join(ROOT, 'xiaoba_review/agent-pool.js'), 'utf8');
  assert.match(src, /错误首行摘要：/);
  assert.match(src, /node\.test\.first_line\|\|node\.test\.message\|\|node\.test\.error_tail/);
  assert.ok(src.indexOf('错误首行摘要：') < src.indexOf('错误尾部（已脱敏 · 仅末段）'));
  assert.match(src, /\/open-review\\\?request=/);
  // Extract note() directly to verify link generation without innerHTML.
  const noteSrc = src.slice(src.indexOf('function note(message){'), src.indexOf('function reportError('));
  const appended = [];
  const box = {
    textContent: '',
    replaceChildren() { appended.length = 0; },
    append(x) { appended.push(x); },
  };
  const ctx = vm.createContext({
    byId: () => box,
    el(tag, text, parent) {
      const node = { tag, textContent: text, href: '' };
      if (parent) parent.append(node);
      return node;
    },
  });
  vm.runInContext(noteSrc, ctx);
  ctx.note('冲突：请打开 /open-review?request=req-abc-123 更换节点');
  const link = appended.find(x => x && typeof x === 'object' && x.tag === 'a');
  assert.ok(link, 'expected clickable anchor');
  assert.equal(link.href, '/open-review?request=req-abc-123');
});

test('review center focusEntryCandidate expands returned group, scrolls #rcList, and pulses', () => {
  const src = fs.readFileSync(MONITOR_JS, 'utf8');
  const start = src.indexOf('function pulseElement(node){');
  const end = src.indexOf('async function select(id){');
  const snippet = src.slice(start, end);

  let scrolledTo = null, itemScrolled = false, focused = false;
  const group = { open: false };
  const classes = new Set();
  const row = {
    classList: { remove: c => classes.delete(c), add: c => classes.add(c) },
    closest: sel => sel === 'details[data-returned-list]' ? group : null,
    getBoundingClientRect: () => ({ top: 420, height: 60 }),
    scrollIntoView: () => { itemScrolled = true; },
  };
  const list = {
    scrollTop: 100, clientHeight: 200,
    querySelector: () => row,
    getBoundingClientRect: () => ({ top: 100, height: 200 }),
    scrollTo: opts => { scrolledTo = opts; },
  };
  const heading = {
    classList: { remove() {}, add() {} },
    setAttribute() {},
    focus: opts => { focused = opts?.preventScroll === true; },
    closest: () => heading,
  };
  const ctx = vm.createContext({
    focusPending: true, entryCandidate: 'cand-1', entryFocus: 'decisions', returnedExpanded: false,
    Tabs: { current: 'review' },
    $: id => ({ rcList: list, rcAsk: heading, rcTitle: heading })[id],
  });
  vm.runInContext(snippet, ctx);
  ctx.focusEntryCandidate('cand-1', true);
  assert.equal(group.open, true);
  assert.equal(ctx.returnedExpanded, true);
  assert.equal(itemScrolled, false);
  assert.ok(scrolledTo && scrolledTo.behavior === 'smooth' && scrolledTo.top > 100);
  assert.equal(classes.has('rc-item-pulse'), true);
  assert.equal(focused, true);
});

test('review center modal puts checkbox above collapsible evidence details and splits hints', () => {
  const src = fs.readFileSync(MONITOR_JS, 'utf8');
  const start = src.indexOf('function renderBasisConfirmations(');
  const end = src.indexOf('function latestValidation(');
  const snippet = src.slice(start, end);
  const controlsPos = snippet.indexOf('${controls}');
  const detailsPos = snippet.indexOf('<details class="rc-basis-evidence-details">');
  assert.ok(controlsPos > 0 && detailsPos > controlsPos);
  assert.match(snippet, /依据材料未就绪，无法提交终审。/);
  assert.match(snippet, /依据材料已就绪，请先勾选上方方法主张与核验路线确认框。/);
});

test('xiaoba-monitor v7 shell guards ready class and write-only storage failure', () => {
  const html = fs.readFileSync(path.resolve(__dirname, '../../../monitor/xiaoba-monitor.html'), 'utf8');
  assert.equal(html.split(/\r?\n/).length - (html.endsWith('\n') ? 1 : 0) < 2500, true);
  assert.match(html, /body\.v7-shell-ready #viewDirector>\.dir-bar/);
  const match = html.match(/<script id="v7-shell-script">([\s\S]*?)<\/script>/);
  assert.ok(match, 'expected v7-shell-script');
  const script = match[1];

  function runShell({ tabs, getVal = 'light', throwOnWrite = false }) {
    const bodyClasses = new Set();
    const sent = [];
    const listeners = {};
    const makeClassList = (set) => ({
      add: (c) => set.add(c),
      remove: (c) => set.delete(c),
      toggle: (c, force) => (force === undefined ? (set.has(c) ? set.delete(c) : set.add(c)) : (force ? set.add(c) : set.delete(c))),
      contains: (c) => set.has(c),
    });
    const makeEl = (tag) => {
      const el = {
        tag, dataset: {}, style: {}, hidden: false, href: '', textContent: '', innerHTML: '', childNodes: [],
        classList: makeClassList(new Set()), attrs: {},
        setAttribute(k, v) { el.attrs[k] = String(v); },
        prepend() {}, append() {}, replaceChildren() {},
        querySelector() { return null; }, querySelectorAll() { return []; },
        addEventListener(type, fn) { listeners[tag + ':' + type] = fn; },
      };
      return el;
    };
    const themeBtns = ['light', 'dark', 'system'].map((v) => Object.assign(makeEl('button'), { dataset: { v7Theme: v } }));
    const created = {};
    const nav = Object.assign(makeEl('nav'), {
      querySelectorAll() { return []; },
      querySelector() { return null; },
    });
    const topbar = Object.assign(makeEl('header'), {
      append(...els) { els.forEach((e) => { if (e.className === 'v7-theme-seg') created.themeSeg = e; }); },
    });
    const dirFrame = Object.assign(makeEl('iframe'), {
      src: 'http://127.0.0.1:8799/director',
      contentWindow: { postMessage: (msg) => sent.push(msg) },
    });
    const byId = {
      dirFrame, stageFrame: null, atlasFrame: null,
      v7RailToggle: makeEl('button'), v7FrameReload: makeEl('button'), v7FrameOpen: makeEl('a'),
    };
    let themeClick = null;
    const origCreate = makeEl;
    const doc = {
      body: { classList: makeClassList(bodyClasses) },
      documentElement: { dataset: {} },
      querySelector: (sel) => (sel === '.wrap > .tabs' ? nav : sel === '.wrap > .top' ? topbar : null),
      getElementById: (id) => byId[id] || null,
      createElement: (tag) => {
        const el = origCreate(tag);
        el.querySelectorAll = (s) => (s === 'button' ? themeBtns : []);
        el.addEventListener = (type, fn) => { if (type === 'click' && el.className === 'v7-theme-seg') themeClick = fn; };
        return el;
      },
    };
    let stored = getVal;
    let shouldThrowWrite = throwOnWrite;
    const sandbox = {
      document: doc,
      location: { origin: 'http://127.0.0.1:8799' },
      matchMedia: () => ({ matches: false, addEventListener() {} }),
      addEventListener() {},
      requestAnimationFrame: (fn) => fn(),
      setTimeout: () => 0,
      URL,
      localStorage: {
        getItem: () => stored,
        setItem: (_, v) => { if (shouldThrowWrite) throw new Error('quota'); stored = v; },
      },
    };
    if (tabs) sandbox.Tabs = tabs;
    vm.runInNewContext(script, sandbox);
    return {
      bodyClasses, sent, doc,
      clickTheme: (mode) => themeClick({ target: { closest: () => ({ dataset: { v7Theme: mode } }) } }),
      setWriteThrow: (flag) => { shouldThrowWrite = flag; },
      getStored: () => stored,
    };
  }

  // Case A: Tabs missing -> v7-shell-ready must NOT be added.
  const noTabs = runShell({ tabs: undefined });
  assert.equal(noTabs.bodyClasses.has('v7-shell-ready'), false);

  // Case B: Tabs valid + write-only localStorage failure -> broadcast uses memTheme, recovers when write succeeds.
  let registered = null;
  const ok = runShell({
    tabs: { current: 'overview', onChange: (fn) => { registered = fn; } },
    getVal: 'light',
    throwOnWrite: true,
  });
  assert.equal(ok.bodyClasses.has('v7-shell-ready'), true);
  assert.equal(typeof registered, 'function');
  ok.sent.length = 0;
  ok.clickTheme('dark');
  assert.equal(ok.doc.documentElement.dataset.theme, 'dark');
  assert.equal(ok.sent.at(-1).theme, 'dark');
  ok.setWriteThrow(false);
  ok.clickTheme('light');
  assert.equal(ok.getStored(), 'light');
  assert.equal(ok.sent.at(-1).theme, 'light');
});
