'use strict'
const {test}=require('node:test')
const assert=require('node:assert/strict')
const vm=require('node:vm')
const {js}=require('../tools/inline-glass.cjs')

function scenario(){
 let pick,observe,resize
 const list={clientWidth:300,offsetWidth:315,scrollTop:500,
  style:{getPropertyValue(){return '15px'}},
  querySelector(){return pick}, getBoundingClientRect(){return {top:20,bottom:420,height:400}}}
 const row=(id,top)=>({dataset:{id},getClientRects(){return [1]},
  getBoundingClientRect(){return {top,bottom:top+110,height:110}}})
 vm.runInNewContext(js.slice(js.indexOf("const list=trace('#rcList')"),js.indexOf('new MutationObserver(syncAppearance)')),{
  trace:()=>list,
  ResizeObserver:class {constructor(fn){resize=fn} observe(){} unobserve(){}},
  MutationObserver:class {constructor(fn){observe=fn} observe(){}}
 })
 return {list,resize,pick(id,top){pick=row(id,top);observe()}}
}

test('同一编号重绘时保留浏览位置，尺寸通知不把焦点外的旧卡拉回来',()=>{
 const s=scenario()
 s.pick('A',45)
 for(let i=0;i<3;i++){
  s.list.scrollTop=700
  s.pick('A',-420);s.resize()
  assert.equal(s.list.scrollTop,700)
 }
 s.pick('A',890);s.resize()
 assert.equal(s.list.scrollTop,700)
})
test('主动换卡仍校正选中项下沿',()=>{
 const s=scenario()
 s.pick('A',45)
 s.pick('B',348)
 assert.equal(s.list.scrollTop,550)
 s.pick('C',-24)
 assert.equal(s.list.scrollTop,500)
})
