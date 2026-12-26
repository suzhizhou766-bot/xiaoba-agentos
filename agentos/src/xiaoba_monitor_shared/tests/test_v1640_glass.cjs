'use strict'
const {test}=require('node:test')
const assert=require('node:assert/strict')
const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path')
const html=fs.readFileSync(path.join(__dirname,'..','xiaoba-monitor.html'),'utf8')
const {inline,css,js:src}=require('../tools/inline-glass.cjs')

test('受管页面与可读源逐字一致且可执行',()=>{
  assert.equal(inline(html)===html,true)
  const script=html.match(/<script id="ag35-runtime">([\s\S]+?)<\/script>/)[1]
  new vm.Script(script)
})

test('光学层只读，保留原有数据、用户操作与深色分支',()=>{
  new vm.Script(src)
  assert.doesNotMatch(src,/\b(fetch|XMLHttpRequest|WebSocket|localStorage|Mock|submit)\b/)
  assert.match(src,/!html\.hasAttribute\('data-dark'\) && !opaque\.matches && !contrast\.matches/)
  assert.match(src,/active && !noMotion\.matches && flow > 0/)
  assert.match(src,/webglcontextlost/)
  assert.match(src,/webglcontextrestored/)
  assert.match(src,/setProperty\("--ag-radius", radius\)/)
  assert.match(css,/border-radius:var\(--ag-radius,28px\)/)
  assert.match(src,/gl\.uniform4f\(u\.optics, m\.r,/)
  assert.match(html,/attributeFilter:\["data-dark","data-frost","data-ag35"\]/)
})
test('四种极光形态共用时钟和数据，断线缺数不补零',()=>{
  const states=vm.runInNewContext('('+src.match(/const STATES = (\{[\s\S]+?\n  \});/)[1]+')')
  assert.deepEqual(Object.values(states).map(s=>s.shape),['water','orbit','butterfly','flower'])
  assert.match(src,/tone\.addEventListener\('click'/)
  const cells={}
  const context={document:{hidden:false,getElementById:id=>cells[id]??={}},
    html:{hasAttribute:()=>true},Tabs:{current:'overview'},
    trace:sel=>sel==='#kpi-todayTasks .val>span'?{textContent:'17'}:null}
  vm.runInNewContext(src.slice(src.indexOf('function syncClock()'),src.indexOf('const list=trace'))+';syncClock()',context)
  assert.equal(cells.agToday.textContent,'17')
  assert.equal(cells.agPending.textContent,'—')
  assert.match(cells.skyHm.textContent,/^\d\d:\d\d$/)
})
test('浅深色常驻轨道透明，保留拖动宽度和同心内弧',()=>{
  const shared=css.slice(css.indexOf('html body .wrap .panel.rc-queue'))
  assert.match(shared,/--edge:6px/)
  assert.match(shared,/\.rc-bar\{position:static!important/)
  assert.match(shared,/\.wrap #viewReview\{grid-template-columns:minmax\(0,1fr\)/)
  assert.match(shared,/--inset:18px/)
  assert.match(shared,/margin:4px var\(--edge\) var\(--edge\)/)
  assert.match(shared,/calc\(var\(--ag-radius,25px\) - var\(--inset\)\)/)
  assert.match(shared,/scrollbar-color:.+ transparent!important/)
  assert.match(shared,/scrollbar-width:auto!important/)
  assert.match(shared,/::-webkit-scrollbar-track\{background:transparent/)
  assert.match(shared,/#log\{margin:4px 6px 18px 4px/)
})
test('项目切换和尺寸变化只滚动当前队列，末项下方留 12 像素',()=>{
  const bounds={top:366,bottom:518,height:152}
  const chosen={getClientRects:()=>[bounds],getBoundingClientRect:()=>bounds}
  const list={clientWidth:305,offsetWidth:320,scrollTop:40,style:{
    getPropertyValue:k=>list[k],setProperty:(k,v)=>{list[k]=v}},
    getBoundingClientRect:()=>({top:40,bottom:480,height:440})}
  const run=vm.runInNewContext('('+src.slice(src.indexOf('function reveal('),src.indexOf('function trackCurrent()'))+')',{list,chosen})
  run();assert.equal(list.scrollTop,90);assert.equal(list['--scroll-width'],'15px')
  bounds.top=39;bounds.bottom=191;run();assert.equal(list.scrollTop,83)
  bounds.top=46;bounds.bottom=198;list.clientWidth=320;run()
  assert.equal(list.scrollTop,83);assert.equal(list['--scroll-width'],'0px')
  list.clientWidth=0;bounds.bottom=680;run();assert.equal(list.scrollTop,83)
})

