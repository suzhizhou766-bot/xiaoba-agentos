'use strict';
const $ = id => document.getElementById(id);
const tokenMeta = document.querySelector('meta[name="xiaoba-page-token"]');
const token = tokenMeta ? tokenMeta.content : '';
if (tokenMeta) tokenMeta.remove();
const TOKEN_EXPIRED_HINT = '监看服务已重启，请按 Command+R 刷新页面后重试';
let snapshot;
let pendingRequest;
// 页面每 5 秒重画一次，发送文本、粘贴框和更换节点表单的内容要留在重画之外，否则原文会丢。
const manualSendTexts=new Map(),manualPasteDrafts=new Map();
const labels = {binding_unavailable:'材料暂不可读 · 已暂停核验',waiting_receipts:'等待独立回执',pending_center:'材料齐备 · 等待裁决中心确认',submitted:'裁决材料中心已接收 · 待用户裁决',stale:'原卡或初审版本已变化',invalidated:'操作者已标记证据失效'};
const replaceDrafts=new Map();
function el(tag, value, parent) {const node=document.createElement(tag);if(value!==undefined)node.textContent=value;if(parent)parent.append(node);return node;}
function note(error) {$('message').textContent=error ? String(error.message||error) : '';}
async function api(path, data) {const response=await fetch('/api/open-review/'+path,data===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Xiaoba-Token':token},body:JSON.stringify(data)});const result=await response.json().catch(()=>({}));if(response.status===403&&(!result.error||result.error==='请从本机监看页面确认提交'||result.error.includes('Command+R')||result.error.includes('过期')||result.error.includes('重启')))throw Error(TOKEN_EXPIRED_HINT);if(!response.ok||!result.ok)throw Error(result.error||'请求失败');return result;}
function action(parent, title, handler) {const b=el('button',title,parent);b.type='button';b.addEventListener('click',async()=>{b.disabled=true;try{note('');await handler();await refresh();}catch(e){note(e);}finally{b.disabled=false;}});return b;}
function download(name, value) {const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}));const a=el('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
function template(card) {const receipt={};for(const key of ['review_request_id','assignment_id','reviewer_role','plan_revision','reviewer_id','source_ref','candidate_sha256','input_digest','card_digest'])receipt[key]=card[key];const isV2=(card.receipt_contract?.version||1)>=2;return {...receipt,receipt_id:crypto.randomUUID(),verdict:'NEEDS_INFO',findings:'',evidence_refs:[],...(isV2?{review_type:card.review_type||'new_experience',score:8,applicability:'',duplicate_of:null}:{}),started_at:null,finished_at:null};}
const selection=new URLSearchParams(location.search);
const requestedId=selection.get('request');
let scrolledToRequest=false,refreshSeq=0;
function selectSources(id, sources) {const select=$(id),previous=select.value||selection.get(id==='dshSelect'?'dsh':'peer');select.replaceChildren();for(const source of sources.filter(s=>!s.node||s.node.enabled&&!s.node.removed)){const option=el('option',source.node?source.node.name+' · '+(source.node.model||'模型未登记'):source.reviewer_id,select);option.value=source.reviewer_id;}if([...select.options].some(o=>o.value===previous))select.value=previous;}
function render(state) {
  snapshot=state;$('connection').textContent='已连接 · 裁决材料收件箱'+(state.inbox_online?'在线':'离线，等待重试');
  selectSources('dshSelect',state.sources.filter(s=>s.kind==='dsh'));selectSources('peerSelect',state.sources.filter(s=>s.kind!=='collaborator'));
  const requestList=$('requests');
  requestList.replaceChildren();
  const requests=requestedId===null?state.requests:state.requests.filter(request=>request.id===requestedId);
  let target=null;
  for(const request of requests){const box=el('section',undefined,requestList);el('h3',labels[request.state]||request.state,box);el('small',request.id+' · 计划版本 '+request.revision,box);el('p','原经验卡 '+request.candidate_id,box);
    if(requestedId!==null)target=box;
    const paused=request.state==='binding_unavailable';
    const readOnly=paused || ['stale','invalidated','value_discarded'].includes(request.state);
    if(readOnly){
      el('p',paused?'原材料暂时无法读取，请检查文件可用性。恢复后将重新核验。':'本轮审查已失效或结束，仅供核对历史。',box);
    }else{
      const a=el('a','打开原卡人工裁决',box);a.href='/?candidate='+encodeURIComponent(request.candidate_id)+'#review';
    }
    const grid=el('div',undefined,box);grid.className='grid';
    for(const assignment of request.assignments){const area=el('details',undefined,grid);area.open=Boolean(assignment.active);const card=assignment.card;const latest=request.receipts.filter(r=>r.assignment_id===assignment.id).at(-1);el('summary',(assignment.role==='dsh'?'审查节点 1':'审查节点 2')+' · '+card.reviewer_id+(assignment.active?'':' · 已替换'),area);const status=!assignment.active?'已替换，保留旧来源和历史':assignment.running?'后台实际执行中':latest?.status==='valid'?'审查已完成 · '+latest.data.verdict:latest?.status==='identity_pending'?'已收到回执 · 来源待核对':latest?.status==='invalid'?'回执退回 · '+latest.reason:assignment.manual&&assignment.manual.status?assignment.manual.status:card.channel==='external_handoff'?'外部交接，等待回执':'后台接入任务卡，等待执行';el('p',readOnly?'只读记录':status,area);el('small','实际来源 '+card.source_ref,area);
      if(readOnly)continue;
      action(area,'导出身份任务卡',()=>download('review-card-'+assignment.id+'.json',card));action(area,'导出回执模板',()=>download('receipt-'+assignment.id+'.json',template(card)));
      if(assignment.active&&assignment.manual){const m=assignment.manual;const panel=el('div',undefined,area);panel.className='manual-channel';
        el('strong','人工介入通道 · '+(m.interface==='web'?'网页节点':'桌面节点')+(m.status?' · '+m.status:''),panel);
        el('p','已打开的旧会话带旧上下文，做独立审查要开新会话。',panel);
        const entryRow=el('p',undefined,panel);el('span','调用入口：',entryRow);
        if(m.interface==='web'&&m.entry){const link=el('a',m.entry,entryRow);link.href=m.entry;link.target='_blank';link.rel='noopener noreferrer';el('span','（点开新标签页；小八不代为启动）',entryRow);}
        else el('code',m.entry||'未登记',entryRow);
        el('p',m.mode==='file'?'桌面节点走文件回执：发送文本只有一句路径；App 写不了文件时点“改用贴回”。':'发送文本是整张任务卡，要求 Agent 按固定格式回复后整段贴回。',panel);
        const box=el('textarea',undefined,panel);box.readOnly=true;box.rows=3;box.value=manualSendTexts.get(assignment.id)||'点“复制发送文本”生成。';
        action(panel,'复制发送文本',async()=>{const r=await api('manual/prepare',{assignment_id:assignment.id});manualSendTexts.set(assignment.id,r.result.send_text);box.value=r.result.send_text;let copied=true;try{await navigator.clipboard.writeText(r.result.send_text);}catch(e){copied=false;}note((copied?'发送文本已生成并复制。':'发送文本已生成，但浏览器没有允许自动复制，请从上面的框里手动复制。')+(r.result.fallback_reason?'工作目录写不了（'+r.result.fallback_reason+'），已改用贴回。':''));});
        action(panel,'标记已发送',async()=>{await api('manual/sent',{assignment_id:assignment.id});note('已记录发送时间；状态转为“等待用户贴回”，不算掉线。');});
        if(m.mode==='file'){action(panel,'检查回执',async()=>{const r=await api('manual/check',{assignment_id:assignment.id});note(r.result.status==='received'?(r.result.receipt.status==='invalid'?'文件回执不合格：'+r.result.receipt.reason+'。让 Agent 改好回执文件后再检查。':'文件回执已收取；仍是身份待核对，请在下方回执处确认实际来源。'):r.result.status==='waiting'?'还没写完（缺 done 标记），状态不变。':'回执被拒：'+(r.result.reason||''));});
          action(panel,'改用贴回',async()=>{await api('manual/prepare',{assignment_id:assignment.id,mode:'paste'});note('已改用贴回；让 Agent 按固定格式回复后整段粘贴。');});
        }else{el('label','粘贴 Agent 按固定格式回复的整段回执',panel);const paste=el('textarea',undefined,panel);paste.rows=6;paste.dataset.draft=assignment.id;paste.value=manualPasteDrafts.get(assignment.id)||'';paste.addEventListener('input',()=>manualPasteDrafts.set(assignment.id,paste.value));paste.placeholder='<!-- receipt:'+assignment.id+' --> … <!-- done:'+assignment.id+' -->';
          action(panel,'粘贴回执',async()=>{const r=await api('manual/paste',{assignment_id:assignment.id,text:paste.value});note('回执处理结果：'+r.result.status+(r.result.reason?' · '+r.result.reason:''));if(r.result.status==='identity_pending'){paste.value='';manualPasteDrafts.delete(assignment.id);}});
        }
        el('p','文件回执与贴回的回执都先记为“身份待核对”；来源确认只能由你点下方“核对实际来源与交接依据”，程序不会自动确认。等待发送或贴回不算掉线、不计失败。',panel);
      }
      if(assignment.active&&card.channel==='backend_adapter')action(area,'调用已登记后台',()=>api('run',{assignment_id:assignment.id}));
      if(assignment.active){
        const seatLabel=assignment.role==='dsh'?'更换审查节点 1':'更换审查节点 2';
        const occupied=new Set(request.assignments.filter(a=>a.active).map(a=>a.source_id));
        const eligible=state.sources.filter(s=>(!s.node||s.node.enabled&&!s.node.removed)&&!['collaborate','collaborator'].includes(s.kind)&&!occupied.has(s.reviewer_id));
        const panel=el('div',undefined,area);panel.className='replace-panel';
        let draft=replaceDrafts.get(assignment.id);
        const toggle=el('button',draft?.open?'收起更换表单':seatLabel,panel);toggle.type='button';
        const form=el('div',undefined,panel);form.hidden=!draft?.open;
        if(form.style)form.style.marginTop='8px';
        if(toggle.addEventListener)toggle.addEventListener('click',()=>{
          const cur=replaceDrafts.get(assignment.id)||{open:false,source_id:'',reason:''};
          cur.open=!cur.open;
          replaceDrafts.set(assignment.id,cur);form.hidden=!cur.open;toggle.textContent=cur.open?'收起更换表单':seatLabel;
        });
        const selLabel=el('label','选择新的独立节点',form);
        const sel=el('select',undefined,selLabel);if(sel.dataset)sel.dataset.replaceSource=assignment.id;
        const placeholder=el('option',eligible.length?'-- 请选择新的独立节点 --':'暂无其他已启用的独立节点',sel);placeholder.value='';
        for(const s of eligible){const opt=el('option',s.node?s.node.name+' · '+(s.node.model||'模型未登记'):s.reviewer_id,sel);opt.value=s.reviewer_id;}
        if(!eligible.length)sel.disabled=true;
        const optionsList=sel.options?(Array.isArray(sel.options)?sel.options:[...sel.options]):[];
        const draftValid=Boolean(draft?.source_id&&optionsList.some(o=>o.value===draft.source_id));
        if(draft?.source_id&&!draftValid){
          draft={...draft,source_id:'',stale:true};
          replaceDrafts.set(assignment.id,draft);
        }
        sel.value=draftValid?draft.source_id:'';
        const staleHint=draft?.stale?el('small','原选节点已不可用或已占用，请重新选择后再确认更换。',form):null;
        if(staleHint&&staleHint.style)staleHint.style.color='var(--warn)';
        if(sel.addEventListener)sel.addEventListener('change',()=>{const cur=replaceDrafts.get(assignment.id)||{open:true,source_id:'',reason:''};cur.source_id=sel.value;cur.stale=false;replaceDrafts.set(assignment.id,cur);if(staleHint)staleHint.textContent='';});
        const rLabel=el('label','替换原因（旧历史将保留）',form);
        const reasonInput=el('input',undefined,rLabel);reasonInput.type='text';if(reasonInput.dataset)reasonInput.dataset.replaceReason=assignment.id;
        reasonInput.placeholder='例如：原节点模型名变更/临时故障，切换独立审查节点';
        reasonInput.value=draft?.reason||'';
        if(reasonInput.addEventListener)reasonInput.addEventListener('input',()=>{const cur=replaceDrafts.get(assignment.id)||{open:true,source_id:sel.value,reason:''};cur.reason=reasonInput.value;replaceDrafts.set(assignment.id,cur);});
        action(form,'确认更换',async()=>{
          const cur=replaceDrafts.get(assignment.id);
          const source=sel.value,reason=reasonInput.value.trim();
          if(!source||cur?.stale||cur?.source_id!==source)throw Error('请先明确选择新的独立节点');
          if(!reason)throw Error('请填写替换原因（旧历史将保留）');
          await api('replace',{request_id:request.id,assignment_id:assignment.id,source_id:source,reason});
          replaceDrafts.delete(assignment.id);
          note('已更换审查节点，旧指派与历史已保留。');
        });
        action(area,seatLabel,async()=>{
          const cur=replaceDrafts.get(assignment.id)||{open:false,source_id:'',reason:''};
          cur.open=true;
          replaceDrafts.set(assignment.id,cur);form.hidden=false;toggle.textContent='收起更换表单';
          if(reasonInput.focus)reasonInput.focus();
        }).hidden=true;
      }
    }
    for(const receipt of request.receipts){const block=el('div',undefined,box);block.className='receipt';el('strong',receipt.data.reviewer_id+' · '+receipt.data.verdict+' · '+receipt.status,block);el('p',receipt.reason||receipt.attestation||'身份待核对；尚未计入双审材料',block);const detail=el('details',undefined,block);el('summary','原始回执与评分',detail);el('pre',JSON.stringify(receipt.data,null,2),detail);if(!readOnly&&receipt.status==='identity_pending')action(block,'核对实际来源与交接依据',async()=>{const note=prompt('记录你已核对的来源或交接依据（不是模型自报身份）');if(note)await api('attest',{receipt_id:receipt.id,expected_digest:receipt.digest,note});});}
    const timeline=el('details',undefined,box);el('summary','完整时间线与投递状态',timeline);el('pre',JSON.stringify({history:request.history,deliveries:request.deliveries},null,2),timeline);
  }
  if(!requests.length){
    const message=requestedId===null?'尚无审查请求。请关联已有经验卡创建任务。':requestedId?'找不到审查请求 '+requestedId+'。请核对链接中的完整请求编号。':'链接缺少完整的审查请求编号。';
    el('p',message,requestList).setAttribute('role','status');
  }
  if(requestedId!==null)el('a','查看全部审查请求',requestList).href='/open-review';
  $('decisions').replaceChildren();
  const packets=requestedId===null?state.decision_packets:state.decision_packets.filter(packet=>packet.request_id===requestedId);
  for(const packet of packets){const box=el('details',undefined,$('decisions'));const data=packet.data;el('summary',(packet.binding_unavailable?'暂不可核验':packet.current?'当前待用户裁决':'历史材料，已失效或被替代')+' · '+data.subject.candidate_id+' · '+data.reviews.map(r=>r.receipt.verdict).join(' / '),box);el('p',data.all_pass?'两方均 PASS；仍需现行验证与用户终审':'存在 FAIL 或资料不足；不能标记为验证通过',box);el('pre',JSON.stringify(data,null,2),box);}
  if(!packets.length)el('p','尚未收到齐备的双审材料。',$('decisions'));
  if(target&&!scrolledToRequest){
    target.scrollIntoView({block:'start'});
    scrolledToRequest=true;
  }
}
async function refresh() {
  const mine=++refreshSeq;
  try{
    const state=await api('state');
    if(mine!==refreshSeq)return;
    const active=document.activeElement,draft=active?.dataset?.draft,replaceReason=active?.dataset?.replaceReason,caret=active?.selectionStart;
    render(state);
    if(draft){
      const next=document.querySelector('textarea[data-draft="'+CSS.escape(draft)+'"]');
      if(next){next.focus();next.setSelectionRange(caret,caret);}
    }else if(replaceReason){
      const next=document.querySelector('input[data-replace-reason="'+CSS.escape(replaceReason)+'"]');
      if(next){next.focus();if(caret!==null&&caret!==undefined)next.setSelectionRange(caret,caret);}
    }
  }catch(e){
    if(mine!==refreshSeq)return;
    $('connection').textContent='连接失败';note(e);
  }
}
$('sourceForm').addEventListener('submit',async event=>{event.preventDefault();try{await api('sources',Object.fromEntries(new FormData(event.target)));note('');await refresh();}catch(e){note(e);}});
$('requestForm').addEventListener('submit',async event=>{event.preventDefault();try{const values=Object.fromEntries(new FormData(event.target));if(!values.review_type)throw Error('请选择审查类型');if(!values.duplicate_of)delete values.duplicate_of;values.evidence=JSON.parse(values.evidence);const signature=JSON.stringify(values);if(!pendingRequest||pendingRequest.signature!==signature)pendingRequest={signature,id:crypto.randomUUID()};values.request_id=pendingRequest.id;await api('requests',values);pendingRequest=null;note('');await refresh();}catch(e){note(e);}});
$('receiptFile').addEventListener('change',async event=>{try{$('receiptBody').value=await event.target.files[0].text();}catch(e){note(e);}});
$('importReceipt').addEventListener('click',async()=>{try{await api('receipts',JSON.parse($('receiptBody').value));note('');await refresh();}catch(e){note(e);}});
$('retry').addEventListener('click',async()=>{try{await api('retry',{});await refresh();}catch(e){note(e);}});
refresh();setInterval(refresh,5000);
