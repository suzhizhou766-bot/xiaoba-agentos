'use strict'
// 一份可读的样式、脚本源。用 node monitor/tools/inline-glass.cjs 从源文件重建受管页面。
// 不依赖联网或第三方打包器。保留 GLSL 的换行，保证 #version 和注释的含义不变。
const fs=require('node:fs'), path=require('node:path'), vm=require('node:vm')
const target=path.join(__dirname,'..','xiaoba-monitor.html')
const read=name=>fs.readFileSync(path.join(__dirname,name),'utf8')
const js=read('aurora-glass.js'), css=read('aurora-glass.css')
function inline(html){
  const withShaders=js.replace(/(const LG_(?:VS|FS) = )\x60(#version 300 es[\s\S]*?)\x60;/g,
    (_,declaration,source)=>declaration+JSON.stringify(source).replaceAll('/', '\\u002f')+';')
  const body=withShaders.split('\n').map(row=>row.trim()).filter(row=>row&&!row.startsWith('//')).join(' ')
  if (body.includes('//') || body.includes('\x60') || /<\/script/i.test(body)) throw Error('需要检查新的内联语法')
  new vm.Script(body)
  const style=css.split('\n').map(row=>row.trim()).join(' ')
  const replace=(input,tag,id,content)=>{
    const start='<'+tag+' id="'+id+'">',end='</'+tag+'>'
    const pos=input.indexOf(start), stop=input.indexOf(end,pos)
    if(pos<0||stop<0||input.lastIndexOf(start)!==pos)throw Error('没有唯一内联位置 '+id)
    return input.slice(0,pos+start.length)+content+input.slice(stop)
  }
  return replace(replace(html,'style','ag35-surface',style),'script','ag35-runtime',body)
}
if(require.main===module){
  const prev=fs.readFileSync(target,'utf8'), next=inline(prev)
  if(prev!==next)fs.writeFileSync(target,next)
}
module.exports={inline,js,css}

