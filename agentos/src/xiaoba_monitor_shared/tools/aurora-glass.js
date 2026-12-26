(() => {
  "use strict";
  const clamp = (v, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, v));
  const lerp = (a, b, t) => a + (b - a) * t;
  const approach = (x, y, k, dt) => x + (y - x) * (1 - Math.exp(-k * dt));
  const PI = Math.PI, TAU = 2 * PI, { sin, cos, pow, sqrt, abs } = Math;
  const noMotion = matchMedia("(prefers-reduced-motion: reduce)");

  /* ================= 四套纯粹统一宝石光色 + 对应几何形态（专为流光天蓝液态玻璃高对比精调） ================= */
  const STATES = {
    guardian: {
      tone: "ice",
      shape: "water",
      rail: "wide",
      rgb: [0.055, 0.647, 0.914],
      colors: [[10, 56, 118], [14, 116, 198], [26, 178, 240], [122, 224, 255], [238, 252, 255]],
      accent: "#0284c7", deep: "#0369a1", light: "#0ea5e9", shine: "#38bdf8",
      skyTag: "冰川蓝 · 舒展",
      modeTag: "常规核验形态",
      sunMorph: 0.0
    },
    inspect: {
      tone: "iris",
      shape: "orbit",
      rail: "wide",
      rgb: [0.486, 0.227, 0.929],
      colors: [[44, 24, 114], [94, 48, 210], [139, 92, 246], [196, 181, 253], [244, 242, 255]],
      accent: "#6d28d9", deep: "#5b21b6", light: "#7c3aed", shine: "#a78bfa",
      skyTag: "鸢尾紫 · 分合",
      modeTag: "双席位并排天平形态",
      sunMorph: 0.12
    },
    revise: {
      tone: "gold",
      shape: "butterfly",
      rail: "wide",
      rgb: [0.918, 0.345, 0.047],
      colors: [[116, 38, 18], [194, 65, 12], [249, 115, 22], [253, 186, 116], [255, 247, 232]],
      accent: "#c2410c", deep: "#9a3412", light: "#ea580c", shine: "#fb923c",
      skyTag: "琥珀金 · 折叠",
      modeTag: "返修批注抽屉生长形态",
      sunMorph: 1.0
    },
    creative: {
      tone: "rose",
      shape: "flower",
      rail: "compact",
      rgb: [0.925, 0.282, 0.600],
      colors: [[110, 18, 72], [190, 24, 93], [236, 72, 153], [249, 168, 212], [255, 241, 248]],
      accent: "#be185d", deep: "#9d174d", light: "#ec4899", shine: "#f472b6",
      skyTag: "玫瑰粉 · 绽开",
      modeTag: "导演分镜四宫格形态",
      sunMorph: 0.35
    }
  };

  /* ================= 全局单态连续变形插值器 ================= */
  const app = {
    curKey: "guardian",
    moving: !noMotion.matches,
    soundOn: false,
    powerTarget: 0.28 + 0.92 * 0.84,
    bevelScale: 1.0,
    rgb: [...STATES.guardian.rgb],
    pal: STATES.guardian.colors.map(c => [...c]),
    weights: { water: 1, orbit: 0, butterfly: 0, flower: 0 },
    sunMorph: 0,
    dialPct: 95
  };


  const rgbToHex = (c) => "#" + c.map(v => clamp(Math.round(v), 0, 255).toString(16).padStart(2, "0")).join("");

  const html = document.documentElement;
  const root = document.querySelector('.wrap');
  const split = root.querySelector('#viewOverview .xbSplit');
  if (!split || typeof Tabs === 'undefined') return;
  const canvas = document.createElement('canvas');
  canvas.id = 'liquidGlassCanvas';
  canvas.setAttribute('aria-hidden','true');
  document.body.prepend(canvas);
  const skyCard = document.createElement('section');
  skyCard.id = 'skyCard';
  skyCard.className = 'panel';
  skyCard.setAttribute('aria-label','本地时间和当前监看数据');
  skyCard.innerHTML = '<canvas id="skyCanvas" aria-hidden="true"></canvas>'
    + '<div class="aurora-row"><span id="agDate"></span><button id="agTone" class="aurora-tone" type="button" title="切换极光形态"></button></div>'
    + '<time class="aurora-time"><span id="skyHm"></span><small id="skySs"></small></time>'
    + '<div class="aurora-row aurora-base"><span>今日任务<b id="agToday"></b></span><span>待你裁决<b id="agPending"></b></span></div>';
  split.prepend(skyCard);

  const trace = (sel) => root.querySelector(sel);
  const contrast = matchMedia('(prefers-contrast: more)');
  const opaque = matchMedia('(prefers-reduced-transparency: reduce)');
  const intensity = document.getElementById('xbTint');
  const movement = document.getElementById('xbMotion');
  let glassEngine;
  let trackUntil = 0;
  let previewState='guardian';
  const tone=skyCard.querySelector('#agTone');
  tone.addEventListener('click',()=>{
    const keys=Object.keys(STATES);
    previewState=keys[(keys.indexOf(previewState)+1)%keys.length];
    syncAppearance();
  });
  function refreshGeometry(duration=0) {
    if(glassEngine) glassEngine.dirty=true;
    trackUntil = Math.max(trackUntil,performance.now()+duration);
  }

  function syncAppearance(){
    const active = !html.hasAttribute('data-dark') && !opaque.matches && !contrast.matches;
    html.toggleAttribute('data-ag35',active);
    const flow = Number(html.dataset.flow ?? movement?.value ?? 2);
    app.moving = active && !noMotion.matches && flow > 0;
    app.speed = flow===1 ? 0.54 : 1;
    const strength = clamp(Number(intensity?.value ?? 46) / 100);
    app.powerTarget = 1.0528 + (0.46-strength)*0.86;
    html.style.setProperty('--ag-wash',String(Math.max(0,strength-.46)*.84));
    let key = Tabs.current==='overview' ? previewState : 'guardian';
    if (['director','stage','atlas'].includes(Tabs.current)) key='creative';
    else if (Tabs.current==='review') {
      key = trace('#rcDetail .choice[data-decision="revise"][aria-pressed=true]') ? 'revise' : 'inspect';
    } else if (Tabs.current==='guardrails') key='inspect';
    if (html.dataset.prism!==key) {
      app.curKey=key;
      html.dataset.prism=key;
      const st=STATES[key];
      html.style.setProperty('--ag-deep',st.deep);
      html.style.setProperty('--ag-rgb',st.rgb.map(v=>Math.round(v*255)).join(' '));
      tone.textContent=st.skyTag;
      tone.setAttribute('aria-label','切换极光形态，当前为'+st.skyTag);
      if (noMotion.matches || !flow) {
        app.rgb=[...st.rgb];app.pal=st.colors.map(c=>[...c]);app.sunMorph=st.sunMorph;
        for(const name in app.weights) app.weights[name]=Number(name===st.shape);
      }
    }
    if (glassEngine) {
      bgDirty=true;lastSky=-9999;refreshGeometry(660);
    }
  }
  function syncClock(){
    if(document.hidden || !html.hasAttribute('data-ag35') || Tabs.current!=='overview')return;
    const d=new Date(),pad=n=>String(n).padStart(2,'0');
    const put=(id,s)=>{let el=document.getElementById(id);if(el.textContent!==s)el.textContent=s;};
    put('agDate',(d.getMonth()+1)+'月'+d.getDate()+'日 · 周'+'日一二三四五六'[d.getDay()]);
    put('skyHm',pad(d.getHours())+':'+pad(d.getMinutes()));
    put('skySs',':'+pad(d.getSeconds()));
    put('agToday',trace('#kpi-todayTasks .val>span')?.textContent.trim()||'—');
    put('agPending',trace('#kpi-reviewQueueSize .val>span')?.textContent.trim()||'—');
  }
  const list=trace('#rcList');
  let chosen, listWidth=0, listAtBottom=false;
  function syncListBottom(){
    const w=list.clientWidth;
    if(!w || !Number.isFinite(list.scrollHeight) || !Number.isFinite(list.clientHeight)) return;
    const max=Math.max(0,list.scrollHeight-list.clientHeight);
    listWidth=w;
    listAtBottom=max>0 && (max-list.scrollTop)<=1;
  }
  list.addEventListener?.('scroll',syncListBottom,{passive:true});
  // 轮询可重建同一张卡。尺寸回调不应把正在浏览别处的人带回旧选中项；列宽收缩恢复底边时仅保持原已贴底的位置。
  const watchSize=new ResizeObserver(()=>{
    const w=list.clientWidth;
    if(w>0 && listWidth>0 && w!==listWidth && listAtBottom && Number.isFinite(list.scrollHeight) && Number.isFinite(list.clientHeight)){
      const max=Math.max(0,list.scrollHeight-list.clientHeight);
      if(max>list.scrollTop) list.scrollTop=max;
    }
    const r=chosen?.getBoundingClientRect(), v=list.getBoundingClientRect();
    reveal(!r || r.top<v.top-0.5 || r.top>=v.bottom);
    syncListBottom();
  });
  function reveal(keepPosition=false){
    if(!list.clientWidth) return;
    const width=list.offsetWidth-list.clientWidth;
    if(list.style.getPropertyValue('--scroll-width')!==width+'px') list.style.setProperty('--scroll-width',width+'px');
    if (keepPosition===true || !chosen || !chosen.getClientRects().length) return;
    const r=chosen.getBoundingClientRect(), view=list.getBoundingClientRect();
    const end=r.bottom-view.bottom+12, start=r.top-view.top-6;
    if(start<-.5) list.scrollTop+=start;
    else if (end>.5 && r.height+18<view.height) list.scrollTop+=end;
  }
  function trackCurrent(){
    const next=list.querySelector('.rc-item[aria-current=true]');
    if(chosen===next) return;
    const same=!!next?.dataset.id && chosen?.dataset.id===next.dataset.id;
    if(chosen)watchSize.unobserve(chosen);
    chosen=next;
    if(chosen)watchSize.observe(chosen);
    reveal(same);
  }
  watchSize.observe(list);
  new MutationObserver(trackCurrent).observe(list,{childList:true,subtree:true,attributes:true,attributeFilter:['aria-current']});
  trackCurrent();
  new MutationObserver(syncAppearance).observe(trace('#rcDetail'),{subtree:true,attributes:true,attributeFilter:['aria-pressed']});
  new MutationObserver(syncAppearance).observe(html,{attributes:true,attributeFilter:['data-dark','data-flow']});
  new MutationObserver(()=>refreshGeometry(650)).observe(document.body,{attributes:true,attributeFilter:['class']});
  for(const m of [noMotion,contrast,opaque])m.addEventListener('change',syncAppearance);
  intensity?.addEventListener('input',syncAppearance);
  movement?.addEventListener('change',syncAppearance);
  Tabs.onChange(()=>{previewState='guardian';syncAppearance();syncClock();requestAnimationFrame(()=>reveal(true))});
  document.addEventListener('visibilitychange',()=>{prevTs=0;bgDirty=true;syncClock();refreshGeometry()});
// 文字、图标和玻璃共用一个变换。只处理鼠标和笔的主键按压。
  const rail=root.querySelector('nav.tabs');
  const movable='nav.tabs > .tab, nav.tabs > .xbJump, #skyCard, #kpis > .kpi, #tcKpis > .kpi, .xbSplit > .xbPanel, .rc-list .rc-item, .xbRow, .xbPending';
  let held=null, cancelled=null;
  // 在玻璃引擎测量布局之前更新，不让浏览器单独合成一个跑在底板前面的文字动画。
  const pressMotion=new Map();
  function stepPress(now){
    for(const [el,m] of pressMotion){
      const dt=Math.max(0,Math.min(70,now-m.time));
      m.time=now;
      const active=held?.el===el && el.isConnected;
      const snap=!app.moving || !html.hasAttribute('data-ag35') || !el.isConnected;
      const k=snap?1:1-Math.exp(-dt/(active?28:42));
      m.x+=((active?held.dx:0)-m.x)*k;
      m.y+=((active?held.dy:0)-m.y)*k;
      m.z+=((active?1:0)-m.z)*k;
      if(snap || (!active && (now-m.end>=210 || m.z<.002))){
        el.style.removeProperty('--ag-offset');
        el.style.removeProperty('--ag-scale');
        el.removeAttribute('data-ag-shift');
        pressMotion.delete(el);
      }else{
        el.setAttribute('data-ag-shift','');
        el.style.setProperty('--ag-offset',m.x.toFixed(3)+'px '+m.y.toFixed(3)+'px');
        el.style.setProperty('--ag-scale',(1-.015*m.z).toFixed(5));
      }
      if(el.parentNode===rail){
        const lens=rail.querySelector('.v7-nav-pill');
        const selected=rail.querySelector('[aria-selected=true][data-ag-shift]');
        if(lens){
          lens.toggleAttribute('data-ag-shift',!!selected);
          for(const prop of ['--ag-offset','--ag-scale']){
            if(selected)lens.style.setProperty(prop,selected.style.getPropertyValue(prop));
            else lens.style.removeProperty(prop);
          }
        }
      }
      refreshGeometry();
    }
  }
  function releasePress(event){
    if(!held)return;
    const {el,id,drag}=held;
    held=null;
    if(event?.type==='pointerup' && drag && el.matches('button')) cancelled={el,id};
    el.removeAttribute('data-ag-held');
    const m=pressMotion.get(el);
    if(m)m.end=performance.now();
    if(el.hasPointerCapture?.(id))el.releasePointerCapture(id);
    if(!document.hidden)refreshGeometry(220);
  }
  root.addEventListener('pointerdown',e=>{
    cancelled=null;
    if(!e.isPrimary || e.button!==0 || !(e.pointerType==='mouse' || e.pointerType==='pen') || held ||
       !html.hasAttribute('data-ag35') || e.target.closest('input,textarea,select,a,summary,[contenteditable=true]'))return;
    const el=e.target.closest(movable);
    const button=e.target.closest('button');
    if(!el || (button && el!==button) || el.disabled)return;
    held={el,id:e.pointerId,x:e.clientX,y:e.clientY,nav:el.matches('.tab,.xbJump'),drag:false,dx:0,dy:0};
    if(app.moving && !pressMotion.has(el))pressMotion.set(el,{x:0,y:0,z:0,time:performance.now()});
    el.setAttribute('data-ag-held','');
    el.setPointerCapture(e.pointerId);
    refreshGeometry(200);
  });
  root.addEventListener('click',e=>{
    if(cancelled && e.detail && cancelled.el.contains(e.target) &&
       (e.pointerId===undefined || e.pointerId===cancelled.id)){
      cancelled=null;
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  },true);
  document.addEventListener('pointermove',e=>{
    if(!held || held.id!==e.pointerId)return;
    const {x,y,nav}=held;
    const dx=e.clientX-x,dy=e.clientY-y;
    if(dx*dx+dy*dy>64)held.drag=true;
    if(noMotion.matches || !app.moving)return;
    held.dx=Math.tanh(dx/65)*(nav?3:6);
    held.dy=Math.tanh(dy/65)*(nav?6:5);
    refreshGeometry(90);
  },{passive:true});
  for(const name of ['pointerup','pointercancel','lostpointercapture']){
    document.addEventListener(name,e=>{if(held?.id===e.pointerId)releasePress(e)},{capture:true});
  }
  window.addEventListener('blur',releasePress);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)releasePress()});
  Tabs.onChange(releasePress);
  rail.addEventListener('scroll',()=>refreshGeometry(),{passive:true});
// 只为同源且路径匹配的工作台附加控件样式。使用原页面的主题标记。
  const workbenchStyle="/* 仅针对三个内嵌页的可点控件，日间选中态从当前监看中心的原始样式生成。 */\n:root[data-ag-workbench][data-ag-light] body :is(\n  .output-info summary,.btn,.task-chip,.model-chip,.seg button,.tabs button,.tools button,.camera-view-toolbar button,\n  .transport button,.preset-grid button,.tree-row,.shot-strip button,.add-buttons button,.btn-props-library,\n  .seg-tab,.pill-btn,.cat-pill,.exp-tab,.mini-btn,.tbtn,.ez-pill,.top-bar button,.viewport-toolbar button,.actions button,.history-group button,\n  .monitor-tools button,.camera-actions button,.properties .wide,.palettePreset button,.scene-images button,.import-box,\n  .toolbar button,.filters button,.quick-prop-pill,.recipe-btn,.topbar button\n):not(.danger,.del,.delete,.remove,.swatch,.color-chip,[data-color],[role=switch],.danger *){\n  \n  background:linear-gradient(108deg,#ffffffe8, #ffffff91 60%,rgb(var(--ag-rgb) / .19))!important;\n  box-shadow:inset 0 1px .8px #fff,inset 0 -1px .8px #ffffffdc,inset 0 0 0 1px rgb(var(--ag-rgb) / .20),0 6px 15px -9px #1d457868!important;\n\n  color:#173554!important;border-color:transparent!important;\n  border-radius:var(--ag-r)!important;text-shadow:none!important;\n  -webkit-user-select:none;user-select:none;\n}\n:root[data-ag-workbench][data-ag-light] body :is(.seg-tabs,.tabs,.export-tabs,.camera-view-toolbar,.tbtn-group,.task-grid,.model-grid,.tools,.seg,.cat-scroller) button{\n  -webkit-backdrop-filter:blur(12px) saturate(1.26);backdrop-filter:blur(12px) saturate(1.26)\n}\n:root[data-ag-workbench][data-ag-light] body :is(\n  .btn,.task-chip,.model-chip,.seg button,.tabs button,.tools button,.camera-view-toolbar button,\n  .transport button,.preset-grid button,.tree-row,.shot-strip button,.add-buttons button,.btn-props-library,\n  .seg-tab,.pill-btn,.cat-pill,.exp-tab,.mini-btn,.tbtn,.ez-pill,.top-bar button,.viewport-toolbar button,.actions button,.history-group button,\n  .monitor-tools button,.camera-actions button,.properties .wide,.palettePreset button,.scene-images button,.import-box,\n  .toolbar button,.filters button,.quick-prop-pill,.recipe-btn,.topbar button\n):is(.on,.active,.selected,.current,.checked,.primary,.gold,.play,[aria-selected=true],[aria-pressed=true],[aria-current=true],[data-active=true]):not(.danger,.del,.delete,.remove,.swatch,.color-chip,[data-color],[role=switch],.danger *){\n  \n  background:linear-gradient(157deg,#ffffffaa,#ffffff5c 70%),rgb(var(--ag-rgb) / .28)!important;\n  color:var(--ag-deep)!important;border-color:rgb(var(--ag-rgb) / .45)!important;\n  box-shadow:inset 0 1px 1px white,inset 0 -1px 1px #ffffffb3,0 4px 10px -6px #153a6857!important;\n\n}\n:root[data-ag-workbench][data-ag-light] body :is(.seg-tab,.exp-tab)[aria-selected=true]::after{display:none!important}\n:root[data-ag-workbench][data-ag-light] body :is(.seg-count,.cat-pill .n,.tree-row .tree-name){background:transparent!important;color:inherit!important}\n/* 深色取景器和播放条上给小按钮加一层亮衬，保留原渐变与内缘。 */\n:root[data-ag-workbench][data-ag-light] body :is(.camera-view-toolbar button,.tbtn-group .tbtn){\n  background-color:#ffffffd4!important\n}\n:root[data-ag-workbench][data-ag-light] body :is(.camera-view-toolbar button,.tbtn-group .tbtn):is(.active,.on,.selected,[aria-pressed=true]){\n  background-color:color-mix(in srgb,rgb(var(--ag-rgb)) 28%,white)!important\n}\n\n/* Same radius and curve in the three embedded workbenches. */\n:root[data-ag-workbench] {\n  --ag-r:27px;\n  --ag-curve:superellipse(1.3219280949);\n}\n:root[data-ag-workbench] body :is(\n    .card,.model-group,.shot-row,.scheme-row,.tree-row,.import-box,.scene-notes,.out,.ref-drop,\n    .monitor,.hierarchy,.inspector,.viewport,.timeline,.modal,.tools,.tabs,.history-group,\n    .atlas-card,.glass-panel,.top-island,.ocean-lens,.inspector-pane,.insp-monitor,.insp-section,\n    .curve-box,.spec-code,.basket-dock,.toast,.seg-tabs,.export-tabs,.status-tag,.meta-chip,\n    .monitor-label,.monitor-time,.save-pill,.pill,.seq-tag,.anim-badge,.brand-badge,.basket-badge,\n    .btn,.task-chip,.model-chip,.seg button,.tabs button,.tools button,.camera-view-toolbar button,\n    .transport button,.preset-grid button,.shot-strip button,.add-buttons button,.btn-props-library,\n    .seg-tab,.pill-btn,.cat-pill,.exp-tab,.mini-btn,.tbtn,.ez-pill,.top-bar button,.viewport-toolbar button,\n    .actions button,.history-group button,.monitor-tools button,.camera-actions button,#promptOut,\n    .properties .wide,.palettePreset button,.scene-images button,.toolbar button,.quick-prop-pill,\n    details,.output-info summary,select,textarea,input:not([type=range],[type=checkbox],[type=radio],[type=file]),\n    .recipe-btn,.topbar button,.no,.filters button,.tree-name,.tbtn-group button,\n    .card div[style*=\"border-left:3px solid var(--acc)\"],.tree-row button,.field>div:not([class]),.badge,.range\n  ),\n:root[data-ag-workbench=stage] body header {\n  border-radius:var(--ag-r)!important;\n  corner-shape:var(--ag-curve)!important;\n}\n\n/* 取景框自身带 12px 左右外间距。宽度从面板可用空间中取得，让四个圆角完整显示。 */\n:root[data-ag-workbench=stage] body .inspector>.monitor {\n  width:auto!important;\n  min-width:0;\n  align-self:stretch;\n}\n:root[data-ag-workbench=stage][data-ag-light] body :is(.field>div,.timeline label):has(>input[type=number]){\n  background-color:rgba(233,240,249,.94)!important;\n  border-color:rgba(65,92,130,.16)!important;\n  border-radius:var(--ag-r)!important;\n  corner-shape:var(--ag-curve)!important;\n}\n";
  function styleWorkbench(frame,section){
    try{
      const doc=frame.contentDocument;
      if(!doc || !doc.head || !doc.defaultView || doc.location.origin!==location.origin ||
         doc.location.pathname!=='/'+section+'/')return;
      const element=doc.documentElement;
      element.setAttribute('data-ag-workbench',section);
      element.toggleAttribute('data-ag-light',html.hasAttribute('data-ag35') && element.dataset.theme!=='dark');
      element.style.setProperty('--ag-rgb',STATES.creative.rgb.map(v=>Math.round(v*255)).join(' '));
      element.style.setProperty('--ag-deep',STATES.creative.deep);
      if(doc.getElementById('ag-controls'))return;
      const style=doc.createElement('style');
      style.id='ag-controls';
      style.textContent=workbenchStyle;
      new MutationObserver(()=>styleWorkbench(frame,section)).observe(element,{attributes:true,attributeFilter:['data-theme']});
      doc.head.append(style);
    }catch{ return; }
  }
  for(const [id,section] of [['dirFrame','director'],['stageFrame','stage'],['atlasFrame','atlas']]){
    const frame=document.getElementById(id);
    if(!frame)continue;
    frame.addEventListener('load',()=>styleWorkbench(frame,section));
    new MutationObserver(()=>styleWorkbench(frame,section)).observe(html,{attributes:true,attributeFilter:['data-ag35']});
    styleWorkbench(frame,section);
  }
  const observed = new WeakSet();
  const panelObserver=new ResizeObserver(()=>refreshGeometry());
  function gatherPanels(){
    // Fixed/sticky headers keep their own backdrop so live text never shows through a scrolling card.
    const panels=Array.from(root.querySelectorAll('.tabs,.kpi,.panel:not(.dir-frame,.rc-bar)')).filter(
      el=>!el.closest('dialog,.drawer') && !el.parentElement.closest('.panel,.kpi'));
    for(const el of panels) {
      if(observed.has(el)) continue;
      observed.add(el);
      el.setAttribute('data-ag-panel','');
      el._round = el.matches('.tabs') ? .12 : el.matches('.kpi') ? .14 : .11;
      el._strength = .90;
      el._frost = el===skyCard ? .24 : el.matches('.tabs,.kpi') ? .38 : .57;
      el._ripple = {x:0,y:0,age:5};
      panelObserver.observe(el);
    }
    return panels;
  }
  root.addEventListener('pointerdown',e=>{
    const el=e.target.closest('[data-ag-panel]');
    if(!el || e.button!==0 || !app.moving || !glassEngine?.ready)return;
    const r=el.getBoundingClientRect();
    el._ripple={x:(e.clientX-r.x)/Math.max(1,r.width),y:(e.clientY-r.y)/Math.max(1,r.height),age:0};
  },{passive:true});
  root.addEventListener('transitionrun',e=>{
    if(['transform','translate','scale','width','height','margin-inline-start','grid-template-columns'].includes(e.propertyName))refreshGeometry(640);
  });
  new MutationObserver(records=>{
    if(records.some(r=>r.type==='attributes'||[...r.addedNodes,...r.removedNodes].some(n=>n.nodeType===1))){
      glassEngine.panels=gatherPanels();refreshGeometry();
    }
  }).observe(root,{childList:true,subtree:true,attributes:true,attributeFilter:['hidden','open']});
  function seeded(seed) {
    let n = seed >>> 0;
    return () => { n = (Math.imul(n, 1664525) + 1013904223) >>> 0; return n / 4294967296; };
  }

  const STRANDS = 60;
  const SEGMENTS = 66;

  function posWater(idx, u, t) {
    const band = idx % 4;
    const k = Math.floor(idx / 4) / (STRANDS / 4);
    const v = cos(PI * k) * 0.52;
    const flip = band % 2 ? 1 : -1;
    const amp = t * 0.55;
    const phase = band * 1.21 + amp;
    const x0 = (u - 0.5) * 2.68;
    const h = pow(Math.max(0, sin(PI * u)), 0.76);
    const y0 = 0.38 * sin(4.35 * x0 + phase + 1.7 * v)
             + 0.27 * cos(2.46 * x0 + band + amp * 0.51)
             + 0.15 * sin(7.11 * x0 + v * 3.82 - amp + band * 0.21) + v * 0.21;
    const curl = 0.25 * cos(phase - x0 * 2.7 + 3.85 * v);
    const rx = x0 + curl * h, ry = (0.19 * flip + 0.84 * y0) * h;
    const rot = -0.13 + 0.04 * sin(t * 0.58);
    return [rx * cos(rot) - ry * sin(rot), rx * sin(rot) + ry * cos(rot)];
  }

  function posOrbit(idx, u, t) {
    const front = idx >= STRANDS / 2;
    const k = (idx % (STRANDS / 2)) / (STRANDS / 2);
    const r = idx % 10 === 0 ? 0.64 : (0.78 + k * 0.42);
    const off = front ? 0 : PI;
    const a = idx % 10 === 0 ? (u * TAU) : (off + u * PI);
    const pitch = idx % 10 === 0 ? 1.0 : (0.30 + 0.08 * sin(0.58 * t));
    const yaw = t * 0.24;
    const rx = cos(a) * r;
    const ry = sin(a) * pitch * r - 0.015 * r * cos(a + yaw);
    const rot = -0.38 + 0.05 * sin(t * 0.72);
    return [rx * cos(rot) - ry * sin(rot), rx * sin(rot) + ry * cos(rot)];
  }

  function posButterfly(idx, u, t) {
    const side = idx < STRANDS / 2 ? -1 : 1;
    const localIdx = idx % (STRANDS / 2);
    const big = localIdx >= 12;
    const k = big ? (localIdx - 12) / (STRANDS / 2 - 12) : localIdx / 12;
    const r = 0.14 + 0.86 * sin(k * PI * 0.5);
    const beat = 0.96 + 0.055 * cos(t * 1.65);
    const f = sin(PI * u), fl = 0.035 * cos(12 * PI * u + 0.2) * f;
    const cx = big
      ? (0.105 + 1.12 * pow(f, 0.64) + 0.26 * u + fl) * 0.94
      : (0.16 + 0.65 * pow(f, 0.63) + 0.085 * (1 - u));
    const cy = big
      ? (-0.148 - 0.59 * sin(PI * u + 0.46) + 0.277 * u)
      : (0.125 + 0.51 * sin(PI * u - 0.87) + 0.19 * u);
    const bend = sin(PI * r);
    const rx = side * beat * (0.015 + r * cx - 0.095 * bend);
    const ry = 0.012 + r * cy + (big ? -0.1 : 0.1) * bend;
    const rot = -0.10 + 0.04 * cos(0.9 * t);
    return [rx * cos(rot) - ry * sin(rot), rx * sin(rot) + ry * cos(rot)];
  }

  function posFlower(idx, u, t) {
    const petalIdx = idx % 12;
    const layer = petalIdx < 6 ? 0 : (petalIdx < 10 ? 1 : 2);
    const cnt = layer === 0 ? 6 : (layer === 1 ? 4 : 2);
    const j = layer === 0 ? petalIdx : (layer === 1 ? petalIdx - 6 : petalIdx - 10);
    const rad = layer === 0 ? 1.02 : (layer === 1 ? 0.72 : 0.45);
    const off = layer === 0 ? 0.22 : (layer === 1 ? 0.76 : 0.35);
    const tw = layer === 0 ? 0.33 : (layer === 1 ? 0.52 : 0.60);
    const fiberK = Math.floor(idx / 12) / 4;
    const v = 0.96 * sin((fiberK - 0.5) * PI);

    const ang = TAU * j / cnt + off + 0.05 * sin(t * 0.4 + layer + 0.5 * j);
    const lean = ang * 2.4 + layer * 0.8 + t * 0.72;
    const radius = rad * (0.95 + 0.06 * sin(j * 2 + layer + 1.2) + 0.036 * sin(t + 0.37 * j));
    const wide = (3.9 + 0.35 * cos(j * 2)) / cnt;
    const s = 0.08 + 0.92 * u;
    const F = ang + v * wide * (0.44 + 0.775 * s) + tw * (s - 1) * 1.82 + 0.14 * sin(4 * s + v * 2 + lean) * s;
    const fall = 0.26 + 0.74 * sqrt(Math.max(1e-6, 1 - pow(abs(v), 2.8)));
    const ff = (0.98 + 0.055 * sin(6.8 * v + lean)) * fall;
    const z = sin(PI * 0.93 * s) * (0.24 + 0.14 * sin(v * 4 + lean)) - 0.21 * v * v * s;
    const r = radius * (s * ff + 0.07 * sin(v * 5 + lean) * s * s * fall);
    const rx = r * cos(F) * (1 + 0.13 * z) + 0.08 * z * rad * fall;
    const ry = (r * sin(F) * (1 + 0.13 * z) - 0.42 * z * rad * fall) * 0.92;
    return [rx, ry];
  }

  /* ================= 离屏流光天蓝 + 60 丝形变底图缓冲（作为 WebGL2 实时折射纹素源） ================= */
  const bgBuf = document.createElement("canvas");
  const bgCtx = bgBuf.getContext("2d");
  let silkT = 0.55;
  let bgDirty = true;

  function resizeBackdropBuffer() {
    const w = Math.max(320, Math.min(1152, Math.round(innerWidth * 0.68)));
    const h = Math.max(240, Math.min(1024, Math.round(innerHeight * 0.68)));
    if (bgBuf.width !== w || bgBuf.height !== h) {
      bgBuf.width = w;
      bgBuf.height = h;
      bgDirty = true;
    }
  }

  function renderSkyAndSilkBackdrop(tSec) {
    const W = bgBuf.width, H = bgBuf.height;
    const [dark, dp, md, lt, sn] = app.pal.map(rgbToHex);

    // 1. 核心流光天蓝基底渐变（始终保持用户选定的清澈流光天蓝基调！）
    const baseG = bgCtx.createLinearGradient(0, 0, W, H);
    baseG.addColorStop(0.00, "#d6f0ff");
    baseG.addColorStop(0.28, "#88c6ff");
    baseG.addColorStop(0.56, "#4d95fa");
    baseG.addColorStop(0.80, "#9ad4ff");
    baseG.addColorStop(1.00, "#dff3ff");
    bgCtx.globalCompositeOperation = "source-over";
    bgCtx.globalAlpha = 1;
    bgCtx.fillStyle = baseG;
    bgCtx.fillRect(0, 0, W, H);

    // 2. 柔光天蓝水波云团（提供丰富明暗色域让液态玻璃边缘折射出迷人的水波曲率！）
    const drift1 = sin(tSec * 0.34);
    const drift2 = cos(tSec * 0.27);
    const drawBlob = (cx, cy, rx, ry, colA, colB) => {
      bgCtx.save();
      bgCtx.translate(cx, cy);
      bgCtx.scale(rx, ry);
      const g = bgCtx.createRadialGradient(0, 0, 0, 0, 0, 1);
      g.addColorStop(0, colA);
      g.addColorStop(0.55, colB);
      g.addColorStop(1, "rgba(255,255,255,0)");
      bgCtx.fillStyle = g;
      bgCtx.fillRect(-1, -1, 2, 2);
      bgCtx.restore();
    };
    drawBlob(W * (0.17 + 0.05 * drift1), H * (0.14 + 0.03 * drift2), W * 0.44, H * 0.42, "rgba(240, 251, 255, 0.92)", "rgba(176, 224, 255, 0.38)");
    drawBlob(W * (0.85 - 0.04 * drift2), H * (0.18 + 0.04 * drift1), W * 0.42, H * 0.46, "rgba(62, 134, 250, 0.80)", "rgba(42, 108, 238, 0.28)");
    drawBlob(W * (0.74 + 0.04 * drift1), H * (0.86 - 0.04 * drift2), W * 0.48, H * 0.44, "rgba(216, 244, 255, 0.88)", "rgba(128, 198, 255, 0.34)");
    drawBlob(W * (0.18 - 0.03 * drift2), H * (0.84 + 0.03 * drift1), W * 0.40, H * 0.42, "rgba(56, 124, 246, 0.72)", "rgba(56, 124, 246, 0.16)");

    // 3. 流动斜向天蓝冰白丝带（流光天蓝灵魂光带，穿过液态玻璃边缘会被弯曲放大！）
    bgCtx.save();
    bgCtx.translate(W * 0.5, H * 0.5);
    bgCtx.rotate(-0.42 + 0.03 * drift1);
    const bandG = bgCtx.createLinearGradient(-W * 0.7, 0, W * 0.7, 0);
    bandG.addColorStop(0.08, "rgba(255,255,255,0)");
    bandG.addColorStop(0.24, "rgba(255,255,255,0.52)");
    bandG.addColorStop(0.36, "rgba(96,174,255,0.22)");
    bandG.addColorStop(0.50, "rgba(38,104,236,0.40)");
    bandG.addColorStop(0.66, "rgba(240,251,255,0.58)");
    bandG.addColorStop(0.84, "rgba(255,255,255,0)");
    bgCtx.fillStyle = bandG;
    bgCtx.fillRect(-W, -H, W * 2, H * 2);
    bgCtx.restore();

    // 4. 60 根交互形变丝光曲面（随当前状态纯粹单色轻盈流淌在流光天蓝中，让玻璃折射出对应状态几何形态！）
    const size = Math.min(W, H) * 0.62;
    const wW = app.weights.water, wO = app.weights.orbit, wB = app.weights.butterfly, wF = app.weights.flower;

    bgCtx.save();
    bgCtx.translate(W * 0.52, H * 0.50);
    bgCtx.scale(size, size);
    bgCtx.lineJoin = "round";
    bgCtx.lineCap = "round";

    // 状态柔和中心光晕（与流光天蓝自然相融，不抢底色、但切换鸢尾/琥珀/玫瑰时卡片折射立刻呈现对应华彩）
    const gState = bgCtx.createRadialGradient(0, 0, 0, 0, 0, 1.35);
    gState.addColorStop(0, md + "52");
    gState.addColorStop(0.52, lt + "26");
    gState.addColorStop(1, md + "00");
    bgCtx.fillStyle = gState;
    bgCtx.fillRect(-1.4, -1.4, 2.8, 2.8);

    // 60 丝同拓扑连续顶点变形绘制（先铺高对比深彩丝光，再叠亮白丝脊，穿透液态玻璃极具流动光学感）
    const ribbonGrad = bgCtx.createLinearGradient(-1.3, -0.45, 1.3, 0.45);
    ribbonGrad.addColorStop(0.00, dp + "26");
    ribbonGrad.addColorStop(0.24, dp + "cc");
    ribbonGrad.addColorStop(0.50, md + "ee");
    ribbonGrad.addColorStop(0.76, sn + "ee");
    ribbonGrad.addColorStop(1.00, dp + "26");

    for (let idx = 0; idx < STRANDS; idx++) {
      const isMain = idx % 8 === 0;
      const isHighlight = idx % 15 === 0;
      bgCtx.beginPath();
      for (let step = 0; step <= SEGMENTS; step++) {
        const u = step / SEGMENTS;
        let x = 0, y = 0;
        if (wW > 0.002) { const p = posWater(idx, u, silkT); x += p[0] * wW; y += p[1] * wW; }
        if (wO > 0.002) { const p = posOrbit(idx, u, silkT); x += p[0] * wO; y += p[1] * wO; }
        if (wB > 0.002) { const p = posButterfly(idx, u, silkT); x += p[0] * wB; y += p[1] * wB; }
        if (wF > 0.002) { const p = posFlower(idx, u, silkT); x += p[0] * wF; y += p[1] * wF; }
        if (step === 0) bgCtx.moveTo(x, y); else bgCtx.lineTo(x, y);
      }
      bgCtx.strokeStyle = isHighlight ? "#ffffff" : ribbonGrad;
      bgCtx.lineWidth = isHighlight ? 0.0085 : (isMain ? 0.0065 : 0.0040);
      bgCtx.globalAlpha = isHighlight ? 0.62 : (isMain ? 0.44 : 0.22);
      bgCtx.stroke();
    }

    // 柔和飘浮微光粒子
    const rand = seeded(42);
    bgCtx.globalCompositeOperation = "screen";
    for (let i = 0; i < 64; i++) {
      const a = TAU * rand(), r = 0.36 + rand() * 0.90;
      const x = cos(a) * 1.28 * r + 0.025 * sin(i + silkT);
      const y = sin(a) * 0.94 * r + 0.020 * cos(i * 3 + silkT);
      const st = pow(rand(), 2.6);
      bgCtx.fillStyle = i % 2 === 0 ? "#ffffff" : sn;
      bgCtx.globalAlpha = (0.28 + st * 0.56) * (0.55 + 0.45 * sin(i + silkT));
      bgCtx.beginPath(); bgCtx.arc(x, y, 0.0022 + st * 0.0055, 0, TAU); bgCtx.fill();
    }
    bgCtx.restore();
    bgDirty = false;
  }

  /* ================= 统一全视口 WebGL2 Apple 光学液态玻璃折射引擎 ================= */
  const LG_VS = `#version 300 es
out vec2 q;
uniform vec2 viewport;
uniform vec4 shape;
void main() {
  vec2 unit = vec2(float(gl_VertexID & 1), float(gl_VertexID >> 1));
  q = shape.z < 0.0 ? unit : (shape.xy + (unit * 2.0 - 1.0) * (shape.zw + 34.0)) / viewport;
  gl_Position = vec4(q.x * 2.0 - 1.0, 1.0 - q.y * 2.0, 0.0, 1.0);
}`;

  const LG_FS = `#version 300 es
precision highp float;
in vec2 q;
out vec4 color;
uniform sampler2D live;
uniform sampler2D scene;
uniform int material;  // 0 卡片，1 极光时钟，2 胶囊底槽，3 滑动透镜，4 导航透镜，5 拓扑选中
uniform vec4 trackBox;
uniform vec2 viewport;
uniform vec4 shape;    // xy = center px, zw = halfSize px (z < 0 draws full backdrop)
uniform vec4 optics;   // x = radius, y = edge bevel px, z = refract power, w = frost
uniform vec3 tint;     // current pure single-state luminous RGB
uniform vec3 touch;    // xy = pointer px (viewport), z = proximity 0..1
uniform vec3 ripple;   // xy = click px (viewport), z = age sec
uniform float sec, ratio, bevelScale, glowPower;

float sat(float x) { return clamp(x, 0.0, 1.0); }
float luma(vec3 c) { return dot(c, vec3(0.2126, 0.7152, 0.0722)); }
float narrow(float d, float w) { float x = d / w; return exp(-x * x); }
vec3 see(vec2 p, float level) { return textureLod(live, clamp(p, 0.002, 0.998), level).rgb; }

vec3 toLinear(vec3 c) {
  c = clamp(c,0.0,1.0);
  return mix(c/12.92,pow((c+0.055)/1.055,vec3(2.4)),step(vec3(0.04045),c));
}
vec3 toDisplay(vec3 c) {
  c = max(c,vec3(0.0));
  return mix(12.92*c,1.055*pow(c,vec3(1.0/2.4))-0.055,step(vec3(0.0031308),c));
}

// 预乘透明度，避免月牙、绸带的半透明部分产生黑边。
vec3 overScene(vec3 base, vec2 uv) {
  vec4 s = textureLod(scene, clamp(uv, 0.0, 1.0), 0.0);
  return base * (1.0 - s.a) + s.rgb;
}

float trackDistance(vec2 p) {
  vec2 h = trackBox.zw;
  vec2 a = abs(p - trackBox.xy);
  return length(vec2(max(a.x - h.x + h.y, 0.0), a.y)) - h.y;
}

vec3 diffuse(vec2 p, float scale) {
  float lev = max(0.45, log2(max(1.0, scale * ratio)));
  vec2 r = scale / viewport;
  vec2 a = vec2(0.92388, 0.38268) * r;
  vec2 b = vec2(-0.38268, 0.92388) * r;
  return 0.25 * (see(p + a, lev) + see(p - a, lev) + see(p + b, lev) + see(p - b, lev));
}

void main() {
  vec2 pixel = q * viewport;
  if (shape.z < 0.0) {
    color = vec4(see(q, 0.0), 1.0);
    return;
  }

  vec2 v = pixel - shape.xy;
  vec2 local = abs(v) - shape.zw + optics.x;
  vec2 corner = max(local, vec2(0.0));
  const float cornerPower = 2.5;
  float L = pow(pow(corner.x, cornerPower) + pow(corner.y, cornerPower), 1.0 / cornerPower);
  float d = optics.x - L - min(max(local.x, local.y), 0.0); // >0 inside glass, <0 outside
  vec2 normal = sign(v) * corner / max(L, 0.0001);
  if (L < 0.0001) {
    normal = local.x > local.y ? vec2(sign(v.x), 0.0) : vec2(0.0, sign(v.y));
  }

  // 有符号距离与屏幕导数都按 CSS 像素计算，避免不同缩放下棱线忽粗忽细。
  float px = clamp(fwidth(d), 0.45, 1.45);
  bool thumb = material >= 3;
  float edge = min(optics.y * bevelScale, optics.x * 0.78);
  float frost = optics.w;
  float strength = sat((glowPower - 0.50) / 0.70);
  vec2 pos = v / max(vec2(1.0), shape.zw);
  vec2 m = touch.xy - pixel;
  float pointerLight = touch.z * exp(-dot(m, m) / 11500.0);
  float hot = touch.z * exp(-dot(m, m) / 2050.0);

  // 先处理外侧像素。接触影窄、离面影宽，朝光的一侧保持透明。
  float down = sat(0.50 + 0.43 * normal.y + 0.19 * normal.x);
  bool navRim = material == 4;
  float feather = navRim ? 0.75 * px : 0.56 * px;
  vec4 under = vec4(0.0);
  if (d < -feather || (navRim && d < feather)) {
    float exterior = min(d,0.0);
    float contrast = 1.0 - smoothstep(0.48, 0.93, luma(see(q, 2.8)));
    float contact = (0.076 + 0.105 * down) * exp(exterior / 1.55);
    float lift = (0.026 + 0.15 * down) * exp(exterior / (thumb ? 5.0 : 12.0)) * smoothstep(-33.0,-9.0,d);
    vec3 shade = mix(vec3(0.04,0.085,0.19),tint * 0.44,0.15);
    under = vec4(shade, (contact+lift)*(0.83+0.45*contrast)*(1.0-pointerLight*0.20));
    if (!navRim || d <= -feather) { color=under; return; }
  }

  // 点击产生一道弯曲背景的波前和一条更弱的回波，直接按位移采样，文字不参与折射。
  vec2 wake = vec2(0.0);
  float crest = 0.0;
  float trough = 0.0;
  if (ripple.z < 0.88) {
    float t = sat(ripple.z / 0.88);
    vec2 dr = pixel - ripple.xy;
    float dist = length(dr);
    float front = dist - clamp(length(shape.zw) * 0.74, 95.0, 252.0) * t * (2.0 - t);
    float env = smoothstep(0.0, 0.055, t) * (1.0 - t) * (1.0 - t);
    float width = 4.5 + 7.0 * t;
    crest = narrow(front, width) * env;
    trough = narrow(front + width * 1.75, width * 1.45) * env;
    wake = dr / max(dist, 1.0) * (crest - 0.72 * trough) * 9.0;
  }

  // 折射控制图案弯曲的宽度，色彩随玻璃厚度变化。两者分开，防止窄倒角产生色块边界。
  float depth = sat(d / edge);
  float clearEdge = 1.0 - smoothstep(0.0, 1.0, depth);
  float span = min(optics.x, min(shape.z,shape.w));
  float x = sat(d / max(1.0, span));
  // 边缘起近似线性，中央导数平滑归零，胶囊两半相接时不产生一道折线。
  float profile = x * (1.25 - 0.25*x*x*x*x);
  float pathLength = mix(0.78,1.0,profile);
  vec2 centerUV = q - (v * (0.016 + 0.012 * strength) + wake) / viewport;
  float reading = smoothstep(0.36, 0.56, frost);
  float blur = mix(19.0, 10.0, strength) * (0.62 + 1.14 * frost + 0.52 * reading);
  vec3 soft = diffuse(centerUV, blur);
  vec3 linework = see(centerUV, log2(max(1.0,blur*ratio*mix(0.15,0.24,reading))));
  vec3 mid = see(centerUV, log2(max(1.0, blur * ratio * 0.59)));
  float busy = smoothstep(0.04, 0.24, length(linework - mid) + 0.36 * length(mid - soft));
  float scatter = sat(0.20 + frost * 0.44 + 0.23 * reading + 0.44 * busy);
  vec3 incoming = mix(mix(linework, mid, 0.39), soft, scatter);
  float shadeLift = 1.0 - smoothstep(0.46, 0.83, luma(soft));
  float tilt = (1.0 - depth) * (1.0 - depth);
  float side = abs(normal.x);
  float pole = abs(normal.y);
  float turn = 2.0 * side * pole;
  float cs = 1.0;
  float shift = 0.0;
  vec3 outside = soft;

  // 先合并折射光与透过主体的光，保留背景里的丝带和局部明暗。
  if (d < edge) {
    float sn = (1.0 - depth) * (1.0 - depth*depth);
    cs = sqrt(max(0.0, 1.0 - sn*sn));
    const float eta = 1.0 / 1.46;
    float ct = sqrt(1.0 - eta*eta*sn*sn);
    float slope = sn * (ct - eta*cs) / max(0.1, ct*cs + eta*sn*sn);
    float thickness = optics.z * (0.51 + 0.63 * strength);
    shift = slope * thickness * (1.0 + 0.19*pointerLight + 0.37*crest);
    vec2 n = normal / viewport;
    vec2 uv = centerUV - n * shift;
    float spread = (0.35 + 0.65*turn) * (thumb ? 1.75 : 0.94);
    vec2 prism = n * min(spread,shift*0.093);
    float lod = 0.36 + 0.50*sn + 0.56*busy;
    vec3 lens = vec3(see(uv+prism,lod).r,see(uv,lod).g,see(uv-prism,lod).b);
    outside = see(q + n * (shift * 0.82),1.20);
    lens = mix(lens,outside,(thumb ? 0.81 : 0.43)*tilt);
    // 折射保留局部纹理，不把大块蓝色天空单独贴到已经着色的边上。
    lens = mix(lens,soft,0.15 + 0.22*busy);
    incoming = mix(incoming,lens,clearEdge * (0.46 + 0.34*strength));
  }
  if (thumb) incoming = mix(incoming,see(q - v*0.14/viewport,2.35),0.44*(1.0-clearEdge));

  // 同一份透射光沿整个曲面着色。吸收和散射均在线性 RGB 中计算，反射高光最后单独叠加。
  float warm = smoothstep(0.22,0.86,tint.r-tint.b);
  vec3 skyNeutral = vec3(1.04,1.0,0.97) * luma(incoming);
  incoming = mix(incoming,skyNeutral,0.32*warm);
  // 阴影和背光细节穿过有色介质，阅读区适当收敛，不再次混入无色背景。
  float contrast = clamp(luma(incoming)-luma(soft),-0.14,0.14);
  incoming += contrast * mix(0.38,0.07,reading);
  vec3 milk = mix(vec3(0.973,0.992,1.0),tint,0.034);
  float haze = 0.073 + 0.34*frost + 0.11*(1.0-strength) + 0.13*shadeLift + 0.078*busy;
  if (material == 2) haze = mix(haze,1.0,0.16);
  if (thumb) haze = mix(haze,0.54,0.63);
  vec3 medium = mix(incoming,milk,haze*(0.67 + 0.33*profile));
  float pool = narrow(pos.x-(0.32 + 0.28*cos(sec*0.47+q.y)),1.12) * narrow(pos.y-1.04,0.94);
  float density = (0.18 + 0.085*glowPower + 0.135*warm + 0.105*pool) * pathLength;
  vec3 dye = mix(vec3(1.0),tint,0.58) + vec3(0.0,0.066,0.0)*warm;
  vec3 transmission = exp(-density*(vec3(1.0)-sqrt(clamp(tint,0.0,1.0))));
  vec3 filtered = toLinear(medium)*transmission;
  float diffuseLight = (0.076 + 0.055*pool + 0.070*warm) * pathLength;
  vec3 result = toDisplay(mix(filtered,toLinear(dye),diffuseLight));

  vec2 light = normalize(vec2(-0.63 + 0.12*sin(sec*0.32),-0.85 + 0.13*cos(sec*0.26))
                         + pointerLight * m * 0.0034);
  float sweep = dot(pos,light) + 0.16*sin(sec*0.33 + shape.x*0.0024);
  float sky = 0.5 - 0.5*pos.y;
  float silk = narrow(sweep-0.93,0.36);
  result = mix(result,vec3(1.0),0.025 + 0.093*sky*sky + 0.126*silk + 0.103*pointerLight);
  if (material == 1) {
    vec2 sceneUV = 0.5 + 0.5*(v - wake*0.40)/shape.zw;
    vec2 roll = normal * (shift*0.37) / shape.zw;
    vec3 clockLayer = overScene(result,sceneUV - roll);
    result = mix(clockLayer,result,0.35*tilt);
  }
  result += vec3(0.11,0.12,0.13)*crest - vec3(0.057,0.046,0.032)*trough;

  if (d < edge) {
    // 滑片越过底槽的部分直接采样外侧。像差随两条弧线的交角增大。
    if (material == 3) {
      vec3 rimEnvironment = mix(vec3(0.040,0.062,0.095),outside*0.34,0.57);
      float offset = trackDistance(pixel + normal * (1.55 * tilt));
      float split = 0.30 + 1.22 * turn;
      vec3 path = smoothstep(vec3(-1.10),vec3(1.10),offset + vec3(-split,0.0,split));
      // 保留透镜外凸处折入的暗色，但用同一条透射曲线染色。
      vec3 env = mix(outside,rimEnvironment,0.32 + 0.19*pole);
      vec3 transmittedEdge = toDisplay(mix(toLinear(env)*transmission,toLinear(dye),0.44*diffuseLight));
      result = mix(result,transmittedEdge,path * (1.0 - smoothstep(0.40,0.87,depth)));
      result = mix(result,mix(milk,tint,0.13),0.28 * narrow(offset+0.72,0.66) * clearEdge);
    }

    // 由局部法线和光源方向得到高光。上下掠射面只露细光，侧边以暗轮廓收住。
    vec2 incident = normalize(light + vec2(0.11*sin(sec*0.44+pos.x),0.0));
    float h = dot(normal, incident);
    float spec = pow(max(0.0,h),12.0);
    float bounce = pow(max(0.0,-h),16.0);
    float streak = narrow(pos.x + 0.38 + 0.36 * sin(sec*0.46+q.y*3.1),0.52);
    float reflection = sat(0.035 + (0.32 + 0.33*streak) * pole * pole +
                           0.87*spec + 0.71*bounce + 0.66*hot + 0.22*crest);
    float fresnel = 0.043 + 0.957 * pow(max(0.0, 1.0 - cs),5.0);
    float dim = 0.19 + 0.31 * side + 0.08 * down + (thumb ? 0.12 : 0.0);
    vec3 rimColor = mix(vec3(0.026,0.055,0.09),outside*0.32,0.34);
    float cut = narrow(d - 0.38, 0.38 + 0.24*px);
    float wall = narrow(d - 1.52, 1.16 + 0.49*turn);
    float shadow = cut*dim + wall*(0.095+0.11*side) * (1.0-reflection);
    if (navRim) shadow *= mix(0.04,1.0,smoothstep(0.52,1.45,d));
    result = mix(result,rimColor, sat(shadow * (1.0 - 0.69*reflection)));
    // 反射弧在角部收尖。回光沿曲率扩散，只在强弯折处出现窄的红蓝分离。
    float focus = 0.75 + 0.44*turn + 0.72*hot;
    float width = 0.24 + 0.26*px + 0.28*reflection;
    float chroma = (thumb ? 1.14 : 0.53) * turn * (0.56 + 0.44*strength);
    vec3 arc = vec3(narrow(d-focus-chroma,width),narrow(d-focus,width),narrow(d-focus+chroma,width));
    float radiance = sat(reflection * (0.84 + 0.22*strength) + fresnel*0.12);
    if (material == 3) radiance *= 0.67 + 0.31 * turn;
    vec3 shine = arc * radiance;
    float inner = narrow(d - (1.56 + 1.85*turn + 1.94*hot),1.65 + 1.4*turn);
    float softLight = inner * (0.028 + 0.21*spec + 0.17*bounce + 0.15*hot) * clearEdge;
    result = mix(result,mix(vec3(1.0),tint,0.13),softLight);
    result = mix(result,vec3(1.0),shine);
    result += vec3(0.98,0.99,1.0) * (0.052*spec + 0.092*hot) * wall;
  }

  // 在设备像素上加固定微抖动，防止平滑折射色带随指针闪烁。
  float grain = fract(52.982 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715)))) - 0.5;
  result = clamp(result + grain * 0.004, 0.0, 1.0);
  float coverage = smoothstep(-feather,feather,d);
  if (navRim && d < feather) {
    float rest = (1.0-coverage)*under.a;
    float a = coverage + rest;
    color = vec4((result*coverage + under.rgb*rest)/max(a,0.00001), a);
  } else {
    color = vec4(result,coverage);
  }
}`;

  class LiquidGlassEngine {
    constructor() {
      this.canvas = document.getElementById("liquidGlassCanvas");

      this.panels = gatherPanels();
      this.ready = false;
      this.dirty = true;
      this.pointer = { x: -900, y: -900, tx: -900, ty: -900, active: 0, tActive: 0 };
      this.power = app.powerTarget;
      this.bevel = app.bevelScale;
      this.transforming = new Set();
      this.t = 0;

      document.addEventListener("pointermove", (e) => {
        this.pointer.tx = e.clientX;
        this.pointer.ty = e.clientY;
        this.pointer.tActive = 1;
      }, { passive: true });
      const leave = () => { this.pointer.tActive = 0; };
      document.addEventListener("pointerleave", leave, { passive: true });
      document.addEventListener("pointercancel", leave, { passive: true });
      document.addEventListener("pointerup", e => { if (e.pointerType === "touch") leave(); }, { passive: true });
      window.addEventListener("blur", leave);

      this.canvas.addEventListener("webglcontextlost", e => {
        e.preventDefault();
        this.ready = false;
        delete document.body.dataset.optics;
        document.body.dataset.glassFallback = "1";
        this.dirty = true;
      });
      this.canvas.addEventListener("webglcontextrestored", () => {
        this.initGL();
        this.resize();
        bgDirty = true;
      });
      this.initGL();
      this.resize();
      window.addEventListener("resize", () => { this.resize(); this.dirty = true; }, { passive: true });
      window.addEventListener("scroll", () => { this.dirty = true; }, { passive: true });
      const ro = new ResizeObserver(() => { this.dirty = true; });
      ro.observe(document.body);
      this.panels.forEach(p => ro.observe(p));
    }

    initGL() {
      try {
        const gl = this.gl = this.canvas.getContext("webgl2", {
          alpha: false, depth: false, stencil: false, antialias: false, powerPreference: "high-performance"
        });
        if (!gl) throw new Error("WebGL2 unavailable");
        const prog = gl.createProgram();
        for (const [type, src] of [[gl.VERTEX_SHADER, LG_VS], [gl.FRAGMENT_SHADER, LG_FS]]) {
          const s = gl.createShader(type);
          gl.shaderSource(s, src);
          gl.compileShader(s);
          if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
          gl.attachShader(prog, s);
          gl.deleteShader(s);
        }
        gl.linkProgram(prog);
        if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
        this.prog = prog;
        this.vao = gl.createVertexArray();
        gl.bindVertexArray(this.vao);

        this.u = {};
        "live scene material trackBox viewport shape optics tint touch ripple sec ratio bevelScale glowPower"
          .split(" ").forEach(k => { this.u[k] = gl.getUniformLocation(prog, k); });

        this.tex = gl.createTexture();
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, this.tex);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);

        this.scene = gl.createTexture();
        gl.activeTexture(gl.TEXTURE1);
        gl.bindTexture(gl.TEXTURE_2D,this.scene);
        gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
        gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,1,1,0,gl.RGBA,gl.UNSIGNED_BYTE,null);
        gl.activeTexture(gl.TEXTURE0);
        this.sceneDirty = true;
        this.ready = true;
        document.body.dataset.optics = "on";
        delete document.body.dataset.glassFallback;
      } catch (err) {
        console.warn("LiquidGlass fallback to CSS:", err.message);
        this.ready = false;
        delete document.body.dataset.optics;
        document.body.dataset.glassFallback = "1";
      }
    }

    resize() {
      resizeBackdropBuffer();
      this.vw = Math.max(1, innerWidth);
      this.vh = Math.max(1, innerHeight);
      this.dpr = Math.min(2.0, Math.max(1, window.devicePixelRatio || 1));
      const width = Math.round(this.vw * this.dpr), height = Math.round(this.vh * this.dpr);
      if (this.canvas.width !== width) this.canvas.width = width;
      if (this.canvas.height !== height) this.canvas.height = height;
      this.texRatio = bgBuf.width / Math.max(1, this.vw);
      this.dirty = true;
    }

    uploadBackdrop() {
      if (!this.ready) return;
      const gl = this.gl;
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, this.tex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, bgBuf);
      gl.generateMipmap(gl.TEXTURE_2D);
    }

    measure() {
      this.dirty = false;
      this.measured = [];
      const boxes = this.panels.map(el => el.getBoundingClientRect());
      this.trackBox = [-900,-900,1,1];
      for (let i = 0; i < this.panels.length; i++) {
        const el = this.panels[i], b = boxes[i];
        if (b.width < 2 || b.height < 2) continue;
        const maxRadius = Math.min(b.width, b.height) * 0.5;
        const scale=el.hasAttribute('data-ag-shift') ? parseFloat(el.style.getPropertyValue('--ag-scale'))||1 : 1;
        const r = Math.min(maxRadius, 27 * scale);
        const radius = r.toFixed(2) + "px";
        if (el._cssRadius !== radius) {
          el.style.setProperty("--ag-radius", radius);
          el._cssRadius = radius;
        }
        // 仅渲染在视口可见范围内的玻璃卡片
        if (b.bottom < -40 || b.top > this.vh + 40) continue;
        const edge = clamp(Math.min(b.width, b.height) * 0.077, 8.5, 18);
        const power = (9 + 0.92 * edge) * el._strength;
        this.measured.push({
          el,
          cx: b.left + b.width * 0.5,
          cy: b.top + b.height * 0.5,
          hw: b.width * 0.5,
          hh: b.height * 0.5,
          r, edge, power, frost: el._frost
        });
      }
    }

    frame(dt, backgroundChanged) {
      if (document.hidden) return;
      const geometryChanged = this.dirty || this.transforming.size || !this.measured;
      if (geometryChanged) this.measure();
      if (!this.ready) return;
      const p = this.pointer;
      // 背景暂停且交互已静止时，保留合成层，不重复绘制整屏。
      if (!app.moving && !backgroundChanged && !geometryChanged &&
          Math.abs(this.power - app.powerTarget) < 0.001 &&
          Math.abs(this.bevel - app.bevelScale) < 0.001 &&
          Math.abs(p.active - p.tActive) < 0.001 &&
          Math.hypot(p.tx - p.x, p.ty - p.y) < 0.1 &&
          !this.panels.some(el => el._ripple.age <= 0.88)) return;
      if (app.moving) this.t += dt;
      this.power = approach(this.power, app.powerTarget, 12, dt);
      this.bevel = approach(this.bevel, app.bevelScale, 10, dt);

      if (p.x < -500 && p.tx > -500) { p.x = p.tx; p.y = p.ty; }
      p.x = approach(p.x, p.tx, 16, dt);
      p.y = approach(p.y, p.ty, 16, dt);
      p.active = approach(p.active, p.tActive, p.tActive ? 12 : 5, dt);

      for (const el of this.panels) {
        if (el._ripple.age < 1.3) el._ripple.age += dt;
      }

      const gl = this.gl, u = this.u;
      if (this.sceneDirty) {
        gl.activeTexture(gl.TEXTURE1);
        gl.bindTexture(gl.TEXTURE_2D,this.scene);
        gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL,true);
        gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,skyCv);
        gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL,false);
        gl.activeTexture(gl.TEXTURE0);
        this.sceneDirty=false;
      }
      gl.viewport(0, 0, this.canvas.width, this.canvas.height);
      gl.useProgram(this.prog);
      gl.bindVertexArray(this.vao);
      gl.uniform1i(u.live, 0);
      gl.uniform1i(u.scene, 1);
      gl.uniform4fv(u.trackBox,this.trackBox);
      gl.uniform1i(u.material,0);
      gl.uniform2f(u.viewport, this.vw, this.vh);
      gl.uniform1f(u.sec, this.t);
      gl.uniform1f(u.ratio, this.texRatio);
      gl.uniform1f(u.bevelScale, this.bevel);
      gl.uniform1f(u.glowPower, this.power);
      gl.uniform3fv(u.tint, app.rgb);
      gl.uniform3f(u.touch, p.x, p.y, p.active);

      // 1. 先满屏绘制实时流光天蓝 + 60 丝曲线背景
      gl.disable(gl.BLEND);
      gl.uniform4f(u.shape, 0, 0, -1, -1);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

      // 2. 同一折射面同时覆盖背景和极光时钟，只把文字留在上方。
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
      for (const m of this.measured) {
        const rp = m.el._ripple;
        gl.uniform1i(u.material,m.el === skyCard ? 1 : 0);
        gl.uniform4f(u.shape, m.cx, m.cy, m.hw, m.hh);
        gl.uniform4f(u.optics, m.r, m.edge, m.power, m.frost);
        gl.uniform3f(u.ripple, m.cx + (2 * rp.x - 1) * m.hw, m.cy + (2 * rp.y - 1) * m.hh, rp.age);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      }

      const picked=trace('#topo .node.sel .box');
      const box=picked?.getBoundingClientRect();
      if(box && box.width>0 && box.bottom>0 && box.top<this.vh){
        const r=Math.min(27,box.width/2,box.height/2);
        gl.uniform1i(u.material,5);
        gl.uniform3f(u.ripple,0,0,5);
        gl.uniform4f(u.shape,box.x+box.width/2,box.y+box.height/2,box.width/2,box.height/2);
        gl.uniform4f(u.optics,r,8,17,.23);
        gl.drawArrays(gl.TRIANGLE_STRIP,0,4);
      }
      const pill=trace('.tabs .v7-nav-pill')?.getBoundingClientRect();
      if(pill && pill.width>0 && pill.height>0 && innerWidth>960){
        gl.uniform1i(u.material,4);
        gl.uniform3f(u.ripple,0,0,5);
        gl.uniform4f(u.shape,pill.x+pill.width/2,pill.y+pill.height/2,pill.width/2,pill.height/2);
        gl.uniform4f(u.optics,Math.min(pill.width,pill.height)/2,8,17,.23);
        gl.drawArrays(gl.TRIANGLE_STRIP,0,4);
      }
    }
  }
  const skyCv = document.getElementById("skyCanvas"), skyPen = skyCv.getContext("2d");
  const ribbonPoses = {
    water: [
      [-8,61,1,7],[2,60,1,8],[10,60,2,7],[18,63,2,5],[26,68,1,2],
      [32,70,0,-1],[38,70,-2,-5],[43,68,-2,-8],[49,63,-2,-11],
      [54,58,-3,-11],[59,54,-3,-10],[65,51,-2,-8],[71,50,-1,-5],
      [76,51,1,-1],[81,53,1,3],[86,58,1,7],[93,63,1,8],[99,64,0,8],[108,63,-2,6]
    ],
    orbit: [
      [-8,69,1,7],[1,66,1,8],[9,62,0,6],[15,59,-1,5],[23,60,-1,5],
      [29,62,0,7],[34,63,-1,9],[40,62,-1,10],[46,60,-1,10],
      [53,58,0,9],[60,57,0,8],[66,56,0,8],[72,56,0,9],
      [78,57,1,9],[84,58,1,8],[90,58,1,6],[96,54,1,5],[102,50,0,6],[108,46,0,7]
    ],
    butterfly: [
      [-8,64,1,6],[0,65,1,7],[10,67,1,7],[19,67,0,6],[29,63,-1,4],
      [40,57,-2,6],[52,49,-2,8],[59,46,-1,9],[61,47,1,8],
      [58,53,3,5],[51,62,3,5],[48,68,1,6],[52,70,-1,7],
      [60,67,-2,8],[70,59,-2,9],[80,52,-1,7],[89,50,1,3],[98,52,1,-2],[108,58,2,-8]
    ],
    flower: [
      [-8,56,-1,6],[6,62,0,6],[21,68,1,4],[37,71,0,-3],[52,69,0.1,-0.5],
      [42,60,1.5,-4.9],[39,44,1.0,3.2],[49,50,-1.4,5.4],[56,69,0.3,0.3],
      [53,48,2.1,1.6],[59,32,0,3.6],[63,48,-2.1,0.7],[60,69,-0.3,0.3],
      [69,50,1,5.1],[78,44,-0.8,3.0],[76,58,-1.4,-4.6],[62,70,-0.1,-0.5],[85,63,0,-4],[108,50,1,-7]
    ]
  };
  const poseNames = Object.keys(ribbonPoses);
  const spline = (a,b,c,d,u) =>
    b + 0.5 * u * (c - a + u * (2*a - 5*b + 4*c - d + u * (3*b - a - 3*c + d)));
  let lastSky = -9999;
  const skySize = { width: 0, height: 0, dpr: 0 };
  const skyObserver = new ResizeObserver(() => { lastSky = -9999; });
  skyObserver.observe(skyCv);

  function drawAurora(ctx, W, H, time, palette) {
    const [night, deep, mid, pale, snow] = palette;
    const {water, orbit, butterfly, flower} = app.weights;
    const end = ribbonPoses.water.length - 1;
    const knots = ribbonPoses.water.map((_,i) => {
      const k = [0,0,0,0];
      for (const name of poseNames) {
        const pt = ribbonPoses[name][i], w = app.weights[name];
        for (let j=0; j<4; j++) k[j] += pt[j] * w;
      }
      const u = i / end, beat = 0.76 * time - 7.2 * u;
      const bloom = (k[0] - 58) * flower;
      k[0] += 1.8 * sin(beat * 0.63) + 0.105 * bloom * sin(time * 0.77)
            + 1.7 * butterfly * cos(time * 0.65 + u * 8);
      k[1] += (1.45 + 1.55 * water) * sin(beat) + 1.45 * cos(beat * 1.43 + u * 2.4);
      k[3] *= 1 + 0.13 * sin(beat + 0.9);
      return k;
    });

    // 双审时只在带内张开一道孔隙。两端的控制截面始终相接。
    const samples = [];
    const steps = 9;
    for (let i=0; i<=end*steps; i++) {
      const a = i/steps, k = Math.min(end-1, Math.floor(a)), u = a-k;
      const at = j => spline(knots[Math.max(0,k-1)][j],knots[k][j],knots[k+1][j],knots[Math.min(end,k+2)][j],u);
      const span = clamp((a - 5.5) / 9.65);
      const gap = orbit * pow(sin(PI*span),1.46) * (10.9 + 1.35 * sin(0.81*time));
      const lum = 0.18 * sin(0.95*time - a*0.64);
      samples.push({x:at(0)*W/100,y:at(1)*H/100,dx:at(2)*W/100,dy:at(3)*H/100,gap:gap*H/100,lum});
    }
    const reflect = ctx.createLinearGradient(0,0,W,-0.15*H);
    const move = 0.026 * sin(time * 0.72);
    [[0,deep],[0.15+move,mid],[0.29,pale],[0.43+move,deep],[0.54,mid],
     [0.625-move,pale],[0.74,mid],[0.82+move,deep],[0.94,pale],[1,mid]].forEach(([p,c])=>reflect.addColorStop(p,c));
    const sheen = ctx.createLinearGradient(0,0,W,0);
    [[0,pale],[0.18,snow],[0.37,mid],[0.57,pale],[0.68+move,"#ffffff"],[0.84,snow],[1,mid]]
      .forEach(([p,c])=>sheen.addColorStop(p,c));

    // 每一面通过半透明渐变和连续的软高光塑形，在翻折处按前后顺序合成。
    const face = (from, to, side) => {
      const lo = from*steps, hi = to*steps;
      const vertex = (i,f,gloss) => {
        const p=samples[i];
        let v = f + (gloss ? p.lum : 0);
        // 在同一个材质坐标系的中线分开，不能让两半各重复一次整条带子的高光。
        if (side < 0) v = Math.min(0,v);
        if (side > 0) v = Math.max(0,v);
        ctx.lineTo(p.x + v*p.dx, p.y + v*p.dy + side*p.gap);
      };
      const glaze = (low,high,col,alpha,gloss=false) => {
        ctx.beginPath();
        for(let i=lo;i<=hi;i++) vertex(i,low,gloss);
        for(let i=hi;i>=lo;i--) vertex(i,high,gloss);
        ctx.closePath();
        ctx.globalAlpha=alpha;ctx.fillStyle=col;ctx.fill();
      };
      glaze(-1,1,reflect,0.64);
      for (let j=0;j<10;j++) {
        const z = j/10;
        glaze(0.06+z*0.9,1,night,0.064);
        glaze(-1,-0.95+z*1.30,sheen,0.071);
        const radius = 0.018 + z*z*0.48;
        glaze(-0.36-radius,-0.36+radius,snow,0.064,true);
      }
      glaze(-1,-0.94,snow,0.63);
      glaze(0.94,1,mid,0.50);
      glaze(0.81,0.91,pale,0.24);
      if (side) {
        // 新展开的内沿只在开口处汇光。
        ctx.beginPath();
        for(let i=lo;i<=hi;i++) if(samples[i].gap>0.15) vertex(i,0,false);
        ctx.lineWidth=0.9;ctx.strokeStyle=snow;ctx.globalAlpha=orbit*0.58;ctx.stroke();
      }
    };
    ctx.save();
    for(const [from,to] of [[0,4],[4,8],[8,12],[12,16],[16,end]]) {
      if(orbit > 0.001) {face(from,to,-1);face(from,to,1);}
      else face(from,to,0);
    }
    ctx.restore();
  }
  function drawMorphingSky(t) {
    const W = skyCv.clientWidth, H = skyCv.clientHeight;
    if (!W || !H) return;
    const dpr = Math.min(2,devicePixelRatio || 1);
    if (skySize.width !== W || skySize.height !== H || skySize.dpr !== dpr) {
      skyCv.width = Math.round(W * dpr); skyCv.height = Math.round(H * dpr);
      Object.assign(skySize,{width:W,height:H,dpr});
    }
    const ctx = skyPen;
    ctx.setTransform(skyCv.width/W,0,0,skyCv.height/H,0,0);
    ctx.clearRect(0,0,W,H);
    const pal = app.pal.map(rgbToHex);
    const [dark,deep,mid,pale,snow]=pal;
    const {water,orbit,butterfly,flower}=app.weights;
    const wash = ctx.createLinearGradient(0,0,0,H);
    wash.addColorStop(0,snow+"11");
    wash.addColorStop(0.31,pale+"26");
    wash.addColorStop(0.50,mid+"55");
    wash.addColorStop(0.68,deep+"ba");
    wash.addColorStop(0.825,dark+"ef");
    wash.addColorStop(1,dark+"fc");
    ctx.fillStyle=wash;ctx.fillRect(0,0,W,H);
    const fog=(x,y,r,col,alpha) => {
      const g=ctx.createRadialGradient(x,y,0,x,y,r);
      g.addColorStop(0,col);g.addColorStop(0.38,col+"77");g.addColorStop(1,col+"00");
      ctx.globalAlpha=alpha;ctx.fillStyle=g;ctx.fillRect(x-r,y-r,2*r,2*r);
      ctx.globalAlpha=1;
    };
    const sx=W*(0.749*water+0.633*orbit+0.740*butterfly+0.862*flower+0.008*cos(t*0.44));
    const sy=H*(0.329*water+0.309*orbit+0.361*butterfly+0.34*flower)+1.4*sin(t*0.5);
    const r = Math.min(H*0.071,W*0.048);
    fog(sx,sy,6.6*r,pale,0.70);
    fog(sx,sy,3.4*r,snow,0.48);
    fog(W*0.25,H*0.71,H*0.54,mid,0.40);
    // 画布采用实际长宽，绘制弯月和太阳时两个轴使用相同的半径。
    ctx.save();ctx.translate(sx,sy);
    const lit=ctx.createLinearGradient(0,-r,0.3*r,r);
    lit.addColorStop(0,"#ffffff");lit.addColorStop(0.53,snow);lit.addColorStop(1,pale);
    ctx.fillStyle=lit;ctx.shadowColor=snow;ctx.shadowBlur=8*dpr;
    const rr=r*0.915,dist=r*lerp(0.62,2.02,app.sunMorph),angle=-0.69;
    ctx.beginPath();
    if(dist>=r+rr) ctx.arc(0,0,r,0,TAU);
    else {
      const a=Math.acos(clamp((r*r+dist*dist-rr*rr)/(2*r*dist),-1,1));
      const b=Math.acos(clamp((rr*rr+dist*dist-r*r)/(2*rr*dist),-1,1));
      ctx.arc(0,0,r,angle+a,angle+TAU-a);
      ctx.arc(cos(angle)*dist,sin(angle)*dist,rr,angle+PI+b,angle+PI-b,true);
    }
    ctx.fill();ctx.restore();
    // 少量随光漂移的细星，留出时间与统计文字的安全区域。
    for(let i=0;i<14;i++){
      const x=(0.37+0.57*((i*0.618)%1))*W, y=H*(0.236+0.192*((i*0.39)%1))+2.0*sin(t*0.61+i);
      ctx.globalAlpha=(0.56+0.29*sin(1.12*t+i*3.2))*(1-0.48*butterfly);
      ctx.fillStyle=snow;ctx.beginPath();ctx.arc(x,y,0.48+(i%4)*0.19,0,TAU);ctx.fill();
    }
    ctx.globalAlpha=1;
    drawAurora(ctx,W,H,t,pal);
    // 统计数字后只留深色透明渐变，最靠下的折叠也在文字上方消隐。
    const quiet=ctx.createLinearGradient(0,H*0.73,0,H-38);
    quiet.addColorStop(0,dark+"00");quiet.addColorStop(1,dark+"b0");
    ctx.fillStyle=quiet;ctx.fillRect(0,H*0.73,W,H*0.28);
  }


  syncAppearance();
  syncClock();
  setInterval(syncClock,1000);
  glassEngine = new LiquidGlassEngine();
  let prevTs=0,lastBgUpdate=-9999,pausedMs=0;
  function masterLoop(now){
    requestAnimationFrame(masterLoop);
    if(pressMotion.size)stepPress(now);
    if(document.hidden || !html.hasAttribute('data-ag35')) {prevTs=0;return;}
    if (now<trackUntil) glassEngine.dirty=true;
    if (prevTs && !glassEngine.dirty && now-prevTs < (app.speed<1?39:30)) return;
    const elapsed = prevTs === 0 ? 16 : now - prevTs;
    const dt = clamp(elapsed * 0.001, 0, 0.065);
    pausedMs += app.moving ? Math.max(0, elapsed - 65) : elapsed;
    const motionTime = (now - pausedMs) * 0.001 * app.speed;
    prevTs = now;

    const target = STATES[app.curKey];
    let colorMoving = false;
    for (let i = 0; i < 3; i++) {
      const nr = approach(app.rgb[i], target.rgb[i], 6.8, dt);
      if (Math.abs(nr - target.rgb[i]) > 0.001) colorMoving = true;
      app.rgb[i] = nr;
    }
    for (let s = 0; s < 5; s++) {
      for (let c = 0; c < 3; c++) {
        app.pal[s][c] = approach(app.pal[s][c], target.colors[s][c], 6.8, dt);
      }
    }
    let shapeMoving = false;
    for (const k of ["water", "orbit", "butterfly", "flower"]) {
      const goal = target.shape === k ? 1 : 0;
      const nw = approach(app.weights[k], goal, 5.4, dt);
      if (Math.abs(nw - goal) > 0.002) shapeMoving = true;
      app.weights[k] = nw;
    }
    const wSum = app.weights.water + app.weights.orbit + app.weights.butterfly + app.weights.flower || 1;
    app.weights.water /= wSum; app.weights.orbit /= wSum; app.weights.butterfly /= wSum; app.weights.flower /= wSum;

    app.sunMorph = approach(app.sunMorph, target.sunMorph, 5.6, dt);

    // 1. 更新离屏流光天蓝 + 60 丝曲线纹理并生成 GPU Mipmap（每 ~33ms 更新一次，顺滑且省电）
    const backgroundChanged = bgDirty || ((app.moving || shapeMoving || colorMoving) && now - lastBgUpdate > 32);
    if (glassEngine.ready && backgroundChanged) {
      if (app.moving && lastBgUpdate > 0) silkT += Math.min(66, now - lastBgUpdate) * 0.00058 * app.speed;
      lastBgUpdate = now;
      renderSkyAndSilkBackdrop(motionTime);
      glassEngine.uploadBackdrop();
    }

    // 2. 绸带与日月先绘入玻璃下方的透明层。变形时跟随刷新，静止时只在需要时更新。
    const skyChanged = lastSky < 0 || glassEngine.sceneDirty || shapeMoving || colorMoving ||
      (app.moving && now - lastSky >= 32);
    if (skyChanged) {
      lastSky = now;
      drawMorphingSky(motionTime);
      glassEngine.sceneDirty=glassEngine.ready;
    }
    glassEngine.frame(dt,backgroundChanged || skyChanged);

  }
  requestAnimationFrame(masterLoop);
})();
