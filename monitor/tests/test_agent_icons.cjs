'use strict'
const test=require('node:test'), assert=require('node:assert/strict'), crypto=require('node:crypto')
const fs=require('node:fs'), path=require('node:path'), vm=require('node:vm')
const page=fs.readFileSync(path.join(__dirname,'../xiaoba-monitor.html'),'utf8')
const api=vm.runInNewContext(page.split('<script id="xb-display">')[1].split('</script>')[0]+'\nxbDisplay',{})
const style=page.split('<style id="xb-material">')[1].split('</style>')[0]
test('四个节点及入口别名匹配本地官方图标',()=>{
 for(const [id,names] of Object.entries({agy:['AGY-Flash','agy_review','Antigravity','AGY'],dsh:['DSH','DeepSeek Harness','DeepSeek','dsh_review'],codex:['Codex','codex','Codex CLI'],codebuddy:['CodeBuddy','codebuddy','CodeBuddy Code']})){
  for(const name of names) {
   assert.equal(api.agentBrand(api.agentName(name)),id)
   assert.match(api.badge(name),new RegExp('data-xb-brand="'+id+'"'))
  }
 }
})
test('不把模型、宿主直办、相似名称和未登记执行者标成这四个产品',()=>{
 for(const label of ['未记录执行者','宿主直办','AGYproxy','CodexHost','CodeBuddyTest','DSH2','Gemini','GPT-5','WorkBuddy','<img src=x>','',null]){
  const icon=api.badge(label)
  assert.doesNotMatch(icon,/data-xb-brand|<img|src=x/)
  assert.match(icon,/xbIcon/)
 }
 assert.equal(api.executor({title:'Codex 任务',author:'CodeBuddy'}),'未记录执行者')
})
test('多人任务保持署名次序并展示实际执行者图标',()=>{
 const value={executor:['DSH','Codex','DSH','CodeBuddy','AGY-Flash']}
 const before=JSON.stringify(value)
 const text=api.executor(value)
 assert.equal(text,'DSH、Codex、CodeBuddy、AGY-Flash')
 assert.deepEqual(Array.from(api.badge(text).matchAll(/data-xb-brand="(\w+)"/g),m=>m[1]),['dsh','codex','codebuddy','agy'])
 assert.equal(JSON.stringify(value),before)
})
test('图标内嵌、完整性符合原资产，深浅色各自使用 Codex 官方版本',()=>{
 const files=['33c5e92d0637cf66a19ea13077cb12f0e95291c0f74d0fc4d88bfb3c4d818917','849fac52ba65b814dfa21ede8281182180ae9a939c5d0ea2fcbe50bc2720b260','605861f74bb8e9327d1fbf0a2c54b3d3fa62e952b81528464c206bc1452263e4','1ecca96720bcb54a6ddb2d4f0604731f9e1633ef9da4d0f8c535d508b207a34a','3628c1891ff84443439bb1905b81a816367b3e994e9de4ee4a3baeb0bc9ab314']
 const urls=[...style.matchAll(/--xbBrandUrl:\s*url\(["']?data:image\/png;base64,([A-Za-z0-9+/=]+)/g)]
 assert.deepEqual(urls.map(m=>crypto.createHash('sha256').update(Buffer.from(m[1],'base64')).digest('hex')),files)
 assert.match(style,/\[data-dark\] \[data-xb-brand=["']?codex/)
 assert.doesNotMatch(style,/--xbBrandUrl:\s*url\(["']?https?:/)
})
