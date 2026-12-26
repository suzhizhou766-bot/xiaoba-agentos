'use strict'
const {test}=require('node:test')
const assert=require('node:assert/strict')
const vm=require('node:vm'), fs=require('node:fs'), path=require('node:path')
const read=file=>fs.readFileSync(path.resolve(__dirname,'..',file),'utf8')
const html=read('xiaoba-monitor.html')
const adapter=html.slice(html.indexOf('const Adapter ='),html.indexOf('   4. 模拟数据'))
function setup(){
 const jobs=[],published=[],conn=[],timers=new Map()
 const sandbox={
   AbortController, setTimeout:(fn,ms)=>{timers.set(fn,ms);return fn},
   clearInterval:id=>timers.delete(id),clearTimeout:id=>timers.delete(id),
   fetch:(url,{signal})=>new Promise(resolve=>jobs.push({url,signal,resolve})),
   h:{onConn:level=>conn.push(level),onData:v=>published.push(v)}
 }
 vm.createContext(sandbox)
 vm.runInContext(adapter.slice(0,adapter.lastIndexOf('})();')+5)+'\nthis.service=Adapter',sandbox)
 return {jobs,published,conn,timers,service:sandbox.service,start:url=>sandbox.service.start({mode:'poll',url,interval:3000},sandbox.h)}
}
const next=()=>new Promise(setImmediate)
test('托管启动直接连接本机状态服务，断线不回退为演示',()=>{
 const f=html.slice(html.indexOf('(async function boot()'),html.indexOf('let rz;'))
 const fields={srcMode:{value:'mock'},srcUrl:{}}
 let mode
 vm.runInNewContext(f,{URL,location:{protocol:'http:',href:'http://local.invalid/'},$:k=>fields[k],connect(){mode=fields.srcMode.value}})
 assert.equal(mode,'poll')
 assert.equal(fields.srcUrl.value,'http://local.invalid/api/status')
})
test('切换数据源时即使旧请求忽略取消也不能覆盖新数据',async()=>{
 const x=setup();x.start('first');x.start('second')
 assert(x.jobs[0].signal.aborted)
 x.jobs[1].resolve({ok:true,json:()=>2});await next()
 x.jobs[0].resolve({ok:true,json:()=>1});await next()
 assert.deepEqual(x.published,[2]);assert.deepEqual([...x.timers.values()],[3000])
 x.service.stop();assert.equal(x.timers.size,0)
})
test('服务不可达时不刷新错误数据，恢复后只保留一个定时器',async()=>{
 const x=setup();x.start('only')
 x.jobs[0].resolve({ok:false,status:503});await next()
 assert.equal(x.conn.at(-1),'down');assert.deepEqual(x.published,[])
 const [retry]=x.timers.keys();x.timers.delete(retry);retry()
 x.jobs[1].resolve({ok:true,json:()=>33});await next()
 assert.equal(x.conn.at(-1),'live');assert.deepEqual(x.published,[33])
 assert.deepEqual([...x.timers.values()],[3000])
})
test('暂停后迟到的响应不更新数据或自动重连',async()=>{
 const x=setup();x.start('only');x.service.stop()
 x.jobs[0].resolve({ok:true,json:()=>1});await next()
 assert.deepEqual(x.published,[]);assert.equal(x.timers.size,0)
})
test('交付信息中文显示，原始对象与正文不被修改',()=>{
 const src=read('monitor-review-center.js')
 const f=src.slice(src.indexOf('function deliveryText('),src.indexOf('function renderTaskDeliveryDetail('))
 const fields={a:{},aRaw:{}}
 const context={$:k=>fields[k]}
 vm.runInNewContext(f,context)
 const record=Object.freeze({decision:'accept',delivery_record:{version:'v1',reason:'<b>original</b>'}})
 context.deliveryEvidence('a',record)
 assert.match(fields.a.textContent,/裁决.*已接受/)
 assert.match(fields.a.textContent,/版本.*v1/)
 assert.match(fields.a.textContent,/原因.*<b>original<\/b>/)
 assert.deepEqual(JSON.parse(fields.aRaw.textContent),record)
})

// 2026-12-20. Exercise the exact shipped display functions without an installed browser.
function presentation(){
 const handlers={}
 let now=1000
 const on=(k,fn)=>{handlers[k]=fn}
 const context={
   performance:{now:()=>now},
   document:{querySelector:()=>null,addEventListener:on},
   window:{addEventListener:on}
 }
 const code=html.split('<script id="xb-display">')[1].split('</script>')[0]
 const api=vm.runInNewContext(code+'\nxbDisplay',context)
 return {api,move:(x,y,type='mouse')=>{now+=16;handlers.pointermove({clientX:x,clientY:y,pointerType:type})},now:()=>now}
}
test('四边使用同一折射宽度，指针由外进入先牵引再回弹并复位',()=>{
 for(const [x,y] of [[-1,0],[1,0],[0,-1],[0,1]]){
   const {api,move,now}=presentation()
   assert.equal(api.bevel,4)
   const shape={el:{isConnected:true},box:[200,200,100,100],edge:[23,api.bevel,42,1]}
   const nodes=[shape],motion=api.droplets(()=>nodes,{matches:false},()=>{})
   move(200+x*105,200+y*105);move(200+x*92,200+y*92)
   assert(motion.active)
   motion.update(now()+80,nodes)
   assert(shape.drag[2]>0)
   assert(Math.abs(shape.outward[0]-x)<.01&&Math.abs(shape.outward[1]-y)<.01)
   motion.update(now()+280,nodes)
   assert(shape.drag[2]<0)
   motion.update(now()+800,nodes)
   assert.equal(shape.drag[2],0);assert.equal(motion.active,false)
 }
})
test('在框内移动、减少动态效果与触摸滚动不触发划入',()=>{
 const {api,move}=presentation(), reduced={matches:false}
 const motion=api.droplets(()=>[{el:{isConnected:true},box:[200,200,100,100],edge:[20,4]}],reduced,()=>{})
 move(180,180);move(160,190);assert(!motion.active)
 reduced.matches=true;move(90,180);move(160,180);assert(!motion.active)
 reduced.matches=false;move(90,180,'touch');move(160,180,'touch');assert(!motion.active)
})
test('用户示例任务逐项区分图标，中文显示保留原始数据',()=>{
 const {api}=presentation()
 const titles=['雪景视频字幕排版','任务记录页交互优化','导演台分镜方案核验','监看中心接口回归','产品短片镜头编排','图鉴检索标签整理','音效素材匹配','素材转码检查']
 assert.equal(new Set(titles.map(name=>api.icon(api.kind(name)[1]))).size,8)
 const t=Object.freeze({title:'subtitle_layout',result_status:'running',author:'Codex',assigned_to:'Other'})
 assert.equal(api.titleFor(t),'subtitle_layout');assert.equal(api.titleHint(t.title),'字幕排版');assert.equal(api.status(t).label,'运行中')
 assert.equal(api.executor(t),'未记录执行者')
 assert.equal(api.executor({executor:['Codex','DeepSeek','Codex']}),'Codex、DeepSeek')
 assert.equal(api.executor({executor_text:'宿主直办'}),'宿主直办')
 assert.equal(api.status({result_status:'new_unknown'}).label,'状态待核实')
 assert.equal(api.timeText('2026-12-19T16:10:00Z'),'00:10')
 assert.equal(t.title,'subtitle_layout')
})

test('审计和诊断正文不替换路径、编号、英文、与状态同名的常用词或空格',()=>{
 const {api}=presentation()
 for(const s of ['日志写入 /work/review/final/notes.md 失败','  Please review the running test output  ',
   '/work/host/active/','test.2026-12-20','task.frozen · /review/final','review','<b>error</b>','worker_seat_stale']){
   assert.equal(api.readable(s),s)
 }
 assert.equal(api.zh('worker_seat_stale'),'执行席位已过期')
 assert.equal(api.zh('task.frozen'),'任务已冻结')
 assert.equal(api.status({result_status:'已完成'}).label,'已完成')
 assert.equal(api.status({result_status:'已完成'}).tone,'done')
})
test('展示业务标题时不按状态词、哈希外形、相同分类或任务编号改名',()=>{
 const {api}=presentation()
 const names=['custom_etl_pipeline','invoice_reconcile_batch','video_review','deadbeef','Review the Test Output',
   'vendor_video_01','vendor_video_02','review','running','example<review>','subtitle_layout','  V1  test  ']
 for(const title of names){
   assert.equal(api.titleFor({title,task_id:'t1'}),title)
   assert.equal(api.titleFor({task_name:title,task_id:title}),title)
   assert.equal(api.titleFor({title,task_id:title}),title)
   assert.equal(api.titleHint(title),title==='subtitle_layout'?'字幕排版':'')
 }
 assert.equal(api.titleFor({title:' ',summary:'  review /final/  '}),'  review /final/  ')
 assert.equal(api.titleFor({task_id:'unknown'}),'未命名任务')
})

test('待评分的四类状态切换不清空原因和诊断',async()=>{
 const src=read('monitor-review-center.js')
 const fragment=src.slice(src.indexOf('let valueQueueBusy=false;'),src.indexOf('async function dispatchValueReview('))
 const original='Please review /work/review/final/notes.md <b>active</b>'
 const items=['needs_info','not_started','started','blocked'].map((status,i)=>({
  task_id:'case'+i,candidate_sha256:'b'.repeat(64),queue_status:i===3?'blocked_event':'awaiting_value_review',
  allowed_actions:i===2?['dispatch']:[],dispatch:{status,block_code:i===1?'binding_invalidated':null},
  reason:original,queue_error:original
 }))
 const el=()=>({children:[],style:{},replaceChildren(){this.children=[]},append(...a){this.children.push(...a)},
  addEventListener(){},set textContent(s){this.value=s;this.replaceChildren()}})
 const fields={},get=id=>fields[id]??=el()
 const env={document:{createElement:el},$:get,setTimeout,clearTimeout,AbortController,
  fetch:async()=>({ok:true,json:async()=>({ok:true,items})}),xbUI:{readable:v=>v}}
 await vm.runInNewContext(fragment+'\nrefreshValueQueue()',env)
 const rows=get('valueReviewRows').children
 assert.equal(rows.length,4)
 assert.deepEqual(rows.map(r=>r.children[2].value),['待补材料','待人工核对','待价值评分','待人工核对'])
 for(const r of rows)assert.deepEqual(r.children[2].children.map(x=>x.value),[original,'诊断：'+original])
})
