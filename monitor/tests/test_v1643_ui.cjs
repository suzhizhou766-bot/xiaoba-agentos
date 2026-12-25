'use strict'
// 新增回归测试 ← 踩坑 2026-12-24（裁决页切回滚动与拓扑首载圆角）、v1.6.41 观察（“已退回”标题键盘焦点）
const {test}=require('node:test')
const assert=require('node:assert/strict')
const fs=require('node:fs')
const path=require('node:path')
const vm=require('node:vm')

const root=path.resolve(__dirname,'..')
const {inline,js,css}=require('../tools/inline-glass.cjs')
const html=fs.readFileSync(path.join(root,'xiaoba-monitor.html'),'utf8')
const reviewJs=fs.readFileSync(path.join(root,'monitor-review-center.js'),'utf8')

test('A1：裁决页默认采用审查列宽，仅在 revise 态展宽，且宽度收缩时仅保留原贴底位置',()=>{
  assert.equal(inline(html),html)
  assert.match(css,/html\[data-ag35\] body \.wrap \.rc-grid\s*\{\s*grid-template-columns:minmax\(296px,\.75fr\) minmax\(0,1\.57fr\);/)
  assert.match(css,/html\[data-ag35\]\[data-prism=revise\] body \.wrap \.rc-grid\s*\{\s*grid-template-columns:minmax\(296px,\.87fr\) minmax\(0,1\.45fr\)/)

  let observe,resize,onScroll
  let pick=null
  const list={
    clientWidth:344,offsetWidth:355,clientHeight:599,scrollHeight:3813,scrollTop:3214,
    style:{getPropertyValue(){return '11px'},setProperty(){}},
    addEventListener(ev,fn){if(ev==='scroll')onScroll=fn},
    querySelector(){return pick},
    getBoundingClientRect(){return {top:20,bottom:619,height:599}}
  }
  const row=(id,top)=>({dataset:{id},getClientRects(){return [1]},getBoundingClientRect(){return {top,bottom:top+96,height:96}}})
  vm.runInNewContext(js.slice(js.indexOf("const list=trace('#rcList')"),js.indexOf('new MutationObserver(syncAppearance)')),{
    trace:()=>list,
    ResizeObserver:class {constructor(fn){resize=fn} observe(){} unobserve(){}},
    MutationObserver:class {constructor(fn){observe=fn} observe(){}}
  })
  pick=row('A',-3000); observe()
  // 1) 在底部时先收起侧栏变宽再展开变窄：贴底误差为 0
  onScroll()
  list.clientWidth=398; list.scrollHeight=3711; list.scrollTop=3112
  resize(); onScroll()
  assert.equal(list.scrollTop,3112)
  list.clientWidth=344; list.scrollHeight=3813
  resize()
  assert.equal(list.scrollTop,3214)

  // 2) 主动向上滚动后，再次收放侧栏不得拉回底部
  list.scrollTop=1607; onScroll()
  list.clientWidth=398; list.scrollHeight=3711; resize()
  assert.equal(list.scrollTop,1607)
  list.clientWidth=344; list.scrollHeight=3813; resize()
  assert.equal(list.scrollTop,1607)

  // 3) 宽度未变时的自动刷新增高，不得把用户强拉到底部
  list.scrollTop=3214; onScroll()
  list.scrollHeight=3950; resize()
  assert.equal(list.scrollTop,3214)
})

test('A2：拓扑矢量外框在入场动画结束、取消与外观类切换后同步重算 R27，且首页严格小于 2500 行',()=>{
  assert.ok(html.split('\n').length<2500,'xiaoba-monitor.html 行数须严格小于 2500')
  assert.match(html,/const syncVectorCorners=\(\)=>\{updateVectorCorners\(\);requestAnimationFrame\(updateVectorCorners\);\};/)
  assert.match(html,/const view=svg\.closest\('\.view'\); for\(const ev of \['animationend','animationcancel'\]\) view\?\.addEventListener\(ev,e=>\{if\(e\.target===view\)syncVectorCorners\(\);\}\);/)
  assert.match(html,/new MutationObserver\(syncVectorCorners\)\.observe\(document\.documentElement,\{attributes:true,attributeFilter:\['class','data-ag35','data-dark'\]\}\)/)
  assert.match(html,/requestAnimationFrame\(updateVectorCorners\);/)
})

test('A3：裁决队列内容变化重绘时保留“已退回”分组标题键盘焦点、展开态与滚动位置',()=>{
  const start=reviewJs.indexOf('const previousSelection=list.querySelector')
  const end=reviewJs.indexOf('const group=list.querySelector("details[data-returned-list]")',start)
  assert.ok(start>0 && end>start)
  const block=reviewJs.slice(start,end)

  function runCase({selectedId,focusTarget}){
    let focused=null
    const cardA={dataset:{id:'A'},focus(opts){focused={kind:'card',id:'A',opts}}}
    const summaryEl={tag:'SUMMARY',focus(opts){focused={kind:'summary',opts}}}
    const nextCardA={dataset:{id:'A'},focus(opts){focused={kind:'card',id:'A',opts}}}
    const nextSummaryEl={tag:'SUMMARY',focus(opts){focused={kind:'summary',opts}}}
    let replaced=false
    const active=focusTarget==='summary'?summaryEl:focusTarget==='card'?cardA:{tag:'BODY'}
    const list={
      scrollTop:1184,
      xbRenderedMarkup:'old',
      contains(el){return !replaced && (el===cardA || el===summaryEl)},
      querySelector(sel){
        if(sel==='.rc-item[aria-current="true"]')return replaced?nextCardA:cardA
        if(sel==='details[data-returned-list] > summary')return replaced?nextSummaryEl:summaryEl
        return null
      },
      querySelectorAll(sel){return sel==='.rc-item'?[replaced?nextCardA:cardA]:[]},
      set innerHTML(v){replaced=true;this._html=v}
    }
    vm.runInNewContext(block,{list,selected:selectedId,markup:'new',document:{activeElement:active}})
    return {focused,scrollTop:list.scrollTop}
  }

  const r1=runCase({selectedId:'A',focusTarget:'summary'})
  assert.equal(r1.focused?.kind,'summary')
  assert.equal(r1.focused?.opts?.preventScroll,true)
  assert.equal(r1.scrollTop,1184)

  const r2=runCase({selectedId:'A',focusTarget:'card'})
  assert.equal(r2.focused?.kind,'card')
  assert.equal(r2.focused?.id,'A')
  assert.equal(r2.focused?.opts?.preventScroll,true)
  assert.equal(r2.scrollTop,1184)

  const r3=runCase({selectedId:null,focusTarget:'summary'})
  assert.equal(r3.focused?.kind,'summary')
  assert.equal(r3.focused?.opts?.preventScroll,true)

  // 无 document 的纯 Node 渲染环境不得抛出 ReferenceError
  const bareList={
    scrollTop:0,
    xbRenderedMarkup:'old',
    querySelector(){return null},
    querySelectorAll(){return []},
    innerHTML:''
  }
  vm.runInNewContext(block,{list:bareList,selected:null,markup:'new'})
  assert.equal(bareList.innerHTML,'new')
})
