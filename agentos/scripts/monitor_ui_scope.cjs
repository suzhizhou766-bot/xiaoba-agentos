'use strict';
// Previous-release parser. Read data only. Never import or evaluate candidate code.
const fs = require('node:fs');
const {parse} = require('internal/deps/acorn/acorn/dist/acorn');
const same = require('node:util').isDeepStrictEqual;
const svg = /^(?:x|y|x1|y1|x2|y2|r|rx|ry|cx|cy|width|height|dx|dy|opacity|d|viewBox|points|stroke(?:-width|-dasharray)?|fill|font-size|font-weight|text-anchor|dominant-baseline|transform)$/;
const name = n => n?.type==='Identifier' ? n.name : n?.type==='Literal' ? n.value : null;
const member = n => n?.type==='MemberExpression' && !n.computed && !n.optional ? name(n.property) : null;
const protectedText = /approv|reject|confirm|decision|permission|submit|dispatch|rcSave|rcSend|\.choice|裁决|批准|驳回|授权|确认提交/i;
function css(a,b) {
  if(a===b)return true;
  // Preserve resource declarations, escapes, generated content and action rules.
  function guarded(s){
    const kept=[];
    for(const block of s.split('}')){
      if(protectedText.test(block) || /(?:url|image(?:-set)?|src|attr|expression|paint|element)\s*\(|@(?:import|namespace|font-face)|-moz-binding|behavior\s*:|\\/i.test(block)){kept.push(block);continue;}
      // Changes that could hide or disable an action must keep its selector
      // and declaration. Other geometry in the very same rule may still vary.
      const selector=block.slice(0,block.lastIndexOf('{')+1);
      for(const item of block.split(/[;{]/)){
        if(/^\s*(?:(?:pointer-events|visibility|content-visibility|opacity|clip-path)\s*:|display\s*:\s*(?:none\b|var\()|(?:user-select|touch-action)\s*:\s*none\b)/i.test(item))
          kept.push([selector,item]);
        if(/content\s*:|[<>\0]|\/\*|\*\//i.test(item))kept.push(item);
      }
    }
    return kept;
  }
  return same(guarded(a),guarded(b)) && !/[\x00-\x08\x0b\x0c\x0e-\x1f]/.test(b);
}
function literal(n,kind) {
  if(n.type!=='Literal')return false;
  const v=n.value;
  if(kind==='align')return /^(start|center|end|nearest)$/.test(v);
  if(kind==='behavior')return /^(instant|smooth|auto)$/.test(v);
  if(kind!=='paint')return false;
  if(typeof v==='number')return Number.isFinite(v) && Math.abs(v)<=100000;
  return typeof v==='string' && v.length<=1024 && /^[\w\s#(),.%+\-]*$/.test(v) &&
    !/(?:url|attr|image|src|expression|var)\s*\(/i.test(v);
}
// Analyze both versions independently. A display method is as capable of
// changing a record as a .style write. Use the SAME receiver proof for both.
// Read syntax only: no dynamic resolution, evaluation or loading user code.
const geometry=/^(?:borderRadius|margin(?:Top|Bottom|Left|Right)?|padding(?:Top|Bottom|Left|Right)?|gap|top|left|right|bottom|transform|translate|fontSize|color|boxShadow)$/;
const displayName=/^(?:el|element|panel|pill|label|card|thumb|track|badge|canvas|frame|icon|marker|tile|overlay|indicator)$/;
const scrollMethods=new Set(['scrollIntoView','scroll','scrollTo','scrollBy']);
const parseScript=s=>parse(s,{ecmaVersion:2025,sourceType:'script',allowHashBang:false});
function walk(n,fn,parent=null){
  if(!n||typeof n!=='object')return;
  if(Array.isArray(n)){for(const item of n)walk(item,fn,parent);return;}
  fn(n,parent);
  for(const child of Object.values(n))walk(child,fn,n);
}
function occurrences(root,id){
  const uses=[];
  walk(root,(n,p)=>{
    if(n.type==='Identifier' && n.name===id && !(p?.property===n&&!p.computed))uses.push(n);
  });
  return uses;
}
function shape(n){
  return JSON.stringify(n,(k,v)=>k==='start'||k==='end'||k==='raw'?undefined:v);
}
// These two bundled renderers also contain local aliases. Recognize the
// complete DOM operations, not just a call named mk, or a preceding focus().
const svgFactory=shape(parseScript('function mk(t,a={},p){const e=document.createElementNS(NS,t);for(const k in a)e.setAttribute(k,a[k]);if(p)p.appendChild(e);return e}').body[0]);
const restoreTemplate=parseScript('function Je(e,n){const a=n.dataset.xbKey,r=()=>Array.from(e.children).filter(l=>l.dataset.xbKey===a),i=a&&r().length===1;return function(){if(!e.isConnected||!e.getClientRects().length)return;const L=i?r():[],c=L.length===1?L[0]:e;c===e&&(e.tabIndex=-1,e.setAttribute("role","group"),e.setAttribute("aria-label",e.closest(".panel")?.querySelector("h2")?.textContent||"列表")),c.focus({preventScroll:!0}),c!==e&&c.scrollIntoView({})}}').body[0];
function effects(tree){
  const parents=new WeakMap(), nodes=[], refs=new Map();
  walk(tree,(n,p)=>{
    parents.set(n,p);nodes.push(n);
    if(n.type==='Identifier' && !(p?.property===n&&!p.computed)){
      if(!refs.has(n.name))refs.set(n.name,[]);
      refs.get(n.name).push(n);
    }
  });
  const uses=id=>refs.get(id)||[];
  const reserved=id=>protectedText.test(id)||/save|persist|commit|store|write/i.test(id);
  const documentFree=uses('document').every(n=>parents.get(n)?.object===n);
  function domOrigin(init){
    const c=init?.callee, v=init?.arguments?.[0];
    return documentFree && init?.type==='CallExpression' && !init.optional &&
      c.object?.name==='document' && ['getElementById','querySelector','createElement'].includes(member(c)) &&
      init.arguments.length===1 && v.type==='Literal' && typeof v.value==='string' && !reserved(v.value);
  }
  const targets=new Map(), defs=new Map(), statements=new Map(), calls=new Map(), constants=new Set();
  function operation(stmt){
    const e=stmt.expression;
    if(e?.type==='AssignmentExpression' && e.operator==='=' && member(e.left.object)==='style' &&
       geometry.test(member(e.left)) && literal(e.right,'paint'))return e.left.object.object;
    if(e?.type==='CallExpression' && !e.optional){
      const method=member(e.callee);
      if(scrollMethods.has(method)||method==='animate'||method==='setAttribute')return e.callee.object;
    }
  }
  for(const n of nodes){
    const p=parents.get(n);
    if(n.type==='VariableDeclarator' && p.kind==='const' && n.id.type==='Identifier' && domOrigin(n.init)){
      if(!defs.has(n.id.name))defs.set(n.id.name,n.id);
      else defs.set(n.id.name,null);
    }
    if(n.type!=='ExpressionStatement'||!['Program','BlockStatement'].includes(p.type))continue;
    const id=operation(n);
    if(id?.type==='Identifier' && !reserved(id.name))targets.set(id,n);
  }
  // Standalone display snippets may contain just the visual operations.
  // No data call, alias, declaration of a method, or invoking code can be
  // present in such a snippet. In mixed scripts require a local DOM origin.
  const params=new Set(), bareSvg=new Set();
  function onlyDisplay(n){
    if(n.type==='FunctionDeclaration' && parents.get(n)===tree && !reserved(n.id.name) &&
       uses(n.id.name).length===1 && n.params.every(a=>a.type==='Identifier' && displayName.test(a.name))){
      for(const id of n.params)params.add(id);
      return n.body.body.every(onlyDisplay);
    }
    if(n.type!=='ExpressionStatement')return false;
    const id=operation(n);
    if(targets.has(id) && displayName.test(id.name))return true;
    const e=n.expression;
    if(e.type==='CallExpression' && name(e.callee)==='mk' && e.arguments.length===2){
      bareSvg.add(e);return true;
    }
    return false;
  }
  const pure=tree.body.every(onlyDisplay) &&
    !nodes.some(n=>n.type==='CallExpression' && !bareSvg.has(n) &&
      !(parents.get(n)?.expression===n && targets.has(n.callee.object)));
  const safe=new Set();
  for(const id of targets.keys()){
    const binding=defs.get(id.name);
    if((binding||(pure&&displayName.test(id.name))) &&
       uses(id.name).every(u=>targets.has(u)||u===binding||(pure&&params.has(u))))safe.add(id.name);
  }
  for(const [id,stmt] of targets){
    if(!safe.has(id.name))continue;
    if(stmt.expression.type==='CallExpression')calls.set(stmt.expression,id.name);
    else statements.set(stmt,id.name);
  }
  if(pure && uses('mk').every(u=>bareSvg.has(parents.get(u)) && parents.get(u).callee===u))
    for(const e of bareSvg)calls.set(e,null);
  const mk=nodes.filter(n=>n.type==='FunctionDeclaration'&&n.id.name==='mk');
  const trustedFactory=documentFree && mk.length===1 && shape(mk[0])===svgFactory &&
    uses('mk').every(u=>u===mk[0].id || parents.get(u).callee===u);
  for(const n of nodes){
    if(trustedFactory && n.type==='BlockStatement'){
      for(let i=1;i<n.body.length;i++){
        const prev=n.body[i-1], e=n.body[i].expression;
        if(prev.type!=='VariableDeclaration'||prev.kind!=='const'||prev.declarations.length!==1)continue;
        const {id,init}=prev.declarations[0];
        if(init?.type==='CallExpression' && name(init.callee)==='mk' && init.arguments[0]?.value==='text' &&
           init.arguments.length===3 && id.type==='Identifier' && e?.type==='AssignmentExpression' &&
           e.operator==='=' && member(e.left)==='textContent' && name(e.left.object)===id.name &&
           occurrences(n,id.name).length===2 && !protectedText.test(shape(init)))calls.set(init,null);
      }
    }
    if(n.type==='FunctionDeclaration' && n.id.name===restoreTemplate.id.name){
      const tail=n.body.body.at(-1)?.argument?.body?.body?.at(-1)?.expression;
      const call=tail?.expressions?.at(-1)?.right;
      if(member(call?.callee)==='scrollIntoView' && call.arguments.length===1 &&
         call.arguments[0].type==='ObjectExpression'){
        // Compare the entire focus restoration function except the options.
        const template=structuredClone(restoreTemplate);
        template.body.body.at(-1).argument.body.body.at(-1).expression.expressions.at(-1).right.arguments=call.arguments;
        if(shape(n)===shape(template))calls.set(call,null);
      }
    }
    if(n.type!=='VariableDeclarator'||parents.get(n).kind!=='const')continue;
    const id=name(n.id);
    if(!['LG_VS','LG_FS','workbenchStyle'].includes(id))continue;
    const others=uses(id).filter(u=>u!==n.id);
    if(others.length===0 && tree.body.length===1 && parents.get(n)===tree.body[0])constants.add(n);
    if(others.length!==1)continue;
    const ref=others[0], use=parents.get(ref);
    if(id==='workbenchStyle'){
      const stmt=parents.get(use), block=parents.get(stmt);
      if(use.type!=='AssignmentExpression'||use.right!==ref||use.operator!=='='||
         member(use.left)!=='textContent'||name(use.left.object)!=='style'||
         stmt?.type!=='ExpressionStatement'||block?.type!=='BlockStatement')continue;
      const pos=block.body.indexOf(stmt), create=block.body[pos-2]?.declarations?.[0];
      const mark=block.body[pos-1]?.expression, append=block.body[pos+2]?.expression;
      if(name(create?.id)==='style' && member(create?.init?.callee)==='createElement' &&
         name(create.init.callee.object)==='doc' && create.init.arguments[0]?.value==='style' &&
         member(mark?.left)==='id' && name(mark.left.object)==='style' && mark.right?.value==='ag-controls' &&
         member(append?.callee)==='append' && member(append.callee.object)==='head' &&
         name(append.callee.object.object)==='doc' && name(append.arguments[0])==='style' &&
         occurrences(block,'style').length===4)constants.add(n);
    }else{
      const array=parents.get(use), loop=parents.get(array);
      if(use.type!=='ArrayExpression'||use.elements[1]!==ref ||
         member(use.elements[0])!==(id==='LG_VS'?'VERTEX_SHADER':'FRAGMENT_SHADER')||
         loop?.type!=='ForOfStatement'||loop.right!==array)continue;
      const code=loop.left.declarations?.[0]?.id?.elements?.[1];
      const sink=loop.body.body?.[1]?.expression;
      const block=parents.get(loop), gl=block?.body?.[0]?.declarations?.[0];
      const ctx=gl?.init?.right;
      if(name(gl?.id)==='gl' && member(ctx?.callee)==='getContext' && ctx.arguments[0]?.value==='webgl2' &&
         code?.type==='Identifier' && member(sink?.callee)==='shaderSource' &&
         name(sink.callee.object)==='gl' && name(sink.arguments[1])===code.name &&
         occurrences(loop,code.name).length===2)constants.add(n);
    }
  }
  return {safe,statements,calls,constants};
}
// Compare complete syntax except proven presentation leaves. An added or
// removed paint statement needs an existing receiver in that same block.
function normalize(tree, styles, info, other) {
  function visit(n,kind='') {
    if(!n || typeof n!=='object')return n;
    if(Array.isArray(n))return n.map(v=>visit(v,kind));
    if(kind && literal(n,kind))return {type:'DisplayValue',kind};
    if(info.constants.has(n) && name(n.id)==='workbenchStyle' && n.init?.type==='Literal' &&
       typeof n.init.value==='string' && n.init.value.includes(':root[data-ag-workbench]')){
      styles.push(n.init.value);
      return {type:n.type,id:visit(n.id),init:'EmbeddedStyle'};
    }
    if(info.constants.has(n) && ['LG_FS','LG_VS'].includes(name(n.id)) &&
       n.init){
      // The trusted inliner turns the same interpolation-free template into a quoted literal.
      const raw=n.init.type==='TemplateLiteral' && n.init.expressions.length===0
        ? n.init.quasis[0].value.cooked : n.init.type==='Literal' ? n.init.value : null;
      if(typeof raw==='string' && raw.startsWith('#version 300 es') && !raw.includes('\0'))
        return {type:n.type,id:visit(n.id),shader:raw.replace(/\b\d+\.\d+\b/g,'\0')};

    }
    const mode={}, call=n.type==='CallExpression' ? member(n.callee) : null;
    if(n.type==='BinaryExpression' && kind==='paint' && ['+','-','*','/'].includes(n.operator))mode.left=mode.right=kind;
    if(n.type==='UnaryExpression' && kind==='paint' && ['-','+'].includes(n.operator))mode.argument=kind;
    if(n.type==='ObjectExpression' && ['svg','scroll','frame','timing'].includes(kind))mode.properties=kind;
    if(n.type==='Property' && n.kind==='init' && !n.computed && !n.method && !n.shorthand) {
      const k=name(n['key']);
      if(kind==='svg' && svg.test(k))mode.value='paint';
      if(kind==='scroll' && ['inline','block','behavior'].includes(k))mode.value=k==='behavior'?'behavior':'align';
      if(kind==='frame' && geometry.test(k))mode.value='paint';
      if(kind==='timing' && ['delay','duration','easing'].includes(k))mode.value='paint';
    }
    if(n.type==='ArrayExpression' && kind==='frame')mode.elements=kind;
    const out={};
    for(const [k,v] of Object.entries(n)){
      if(k==='start'||k==='end')continue;
      if(k==='body' && ['Program','BlockStatement'].includes(n.type)){
        const names=new Set();
        out[k]=v.filter(stmt=>{
          const id=info.statements.get(stmt);
          if(!id||!other.safe.has(id))return true;
          names.add(id);
          return false;
        }).map(stmt=>visit(stmt));
        out.paintTargets=[...names].sort();
      }else if(k==='arguments' && info.calls.has(n) &&
               (info.calls.get(n)===null || other.safe.has(info.calls.get(n)))){
        out[k]=v.map((a,i)=>{
          let m='';
          if(scrollMethods.has(call)&&i===0)m='scroll';
          if(call==='setAttribute' && i===1 && v[0].type==='Literal' && svg.test(v[0].value))m='paint';
          if(call==='animate' && i<2)m=i===0?'frame':'timing';
          if(name(n.callee)==='mk' && i===1 && v[0].type==='Literal' && /^(text|path|rect|line|circle|g|svg)$/.test(v[0].value))m='svg';
          return visit(a,m);
        });
      }else out[k]=visit(v,mode[k]||'');
    }
    return out;
  }
  return visit(tree);
}
function js(a,b) {
  if(a===b)return true;
  const left=[],right=[],old=parseScript(a),next=parseScript(b);
  const before=effects(old),after=effects(next);
  return same(normalize(old,left,before,after),normalize(next,right,after,before)) &&
    left.length===right.length && left.every((v,i)=>css(v,right[i]));
}
function html(a,b) {
  // Preserve tag skeleton, script count/order, event attributes and bindings.
  const extract=s=>{
    const parts=[];
    const frame=s.replace(/<(script|style)\b[^<>]*>([\s\S]*?)<\/\1\s*>|<(h[1-6]|legend|title)\b[^<>]*>([^<>]*)<\/\3\s*>|<(?:div|section|main|aside|header|footer|article|figure)\b(?: [\w-]+="[^"<>]*")*? style="([^"<>&{}]*)"(?=[\s>])/gi,
      (all,t,body,h,label,inline)=>{
        if(inline!==undefined){
          parts.push({tag:'style',value:inline});
          return all.slice(0,all.length-inline.length-1)+'\0"';
        }
        const tag=(t||h).toLowerCase(), start=all.indexOf('>')+1, value=body??label;
        parts.push({tag,value});
        return all.slice(0,start)+'\0'+all.slice(start+value.length);
      });
    return {frame,parts};
  };
  if(a.includes('\0')||b.includes('\0'))return false;
  const x=extract(a),y=extract(b);
  return x.frame===y.frame && x.parts.length===y.parts.length && x.parts.every(({tag,value},i)=>{
    const n=y.parts[i];
    if(n.tag!==tag)return false;
    if(value===n.value)return true;
    if(tag==='style')return css(value,n.value);
    if(tag==='script')return js(value,n.value);
    return !protectedText.test(value+n.value) && /^[\p{L}\p{N}\p{Zs}·，。、（）()—\-]{1,100}$/u.test(n.value);
  });
}
function compare([file,a,b]) {
  if(file.endsWith('.css'))return css(a,b);
  if(file.endsWith('.js'))return js(a,b);
  if(file.endsWith('.html'))return html(a,b);
  return false;
}
if(require.main===module) {
  try {
    const pairs=JSON.parse(fs.readFileSync(0,'utf8'));
    if(pairs.length && pairs.every(compare))process.stdout.write('ui');
  }catch{process.exitCode=1;}
}
