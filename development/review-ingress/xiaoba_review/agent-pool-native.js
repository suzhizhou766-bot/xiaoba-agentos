// Mount nodes in the existing overview topology; no tab, iframe or separate page.
(() => {
  const topo=document.getElementById('topo'),pool=window.XiaobaAgentPool;
  if(!topo||!pool||typeof NODE_EL==='undefined'||typeof EDGES==='undefined')return;
  topo.setAttribute('role','group');
  for(const id of ['agy','dsh'])if(NODE_EL[id]){const old=NODE_EL[id].g;old.dataset.agentPoolLegacy='true';old.setAttribute('aria-hidden','true');old.setAttribute('tabindex','-1');}
  const legacyEdges=['gate>agy','gate>dsh','agy>judge','dsh>judge'];
  for(const id of legacyEdges)if(EDGES[id])EDGES[id].el.dataset.agentPoolLegacy='true';
  // The original mock/live monitor can refresh; never show its old Agent traffic
  // as evidence that these newly registered nodes have executed a task.
  const originalRender=renderTopo;
  renderTopo=function(){originalRender();for(const id of legacyEdges)if(EDGES[id])EDGES[id].rate=0;for(let i=pkts.length-1;i>=0;i--)if(legacyEdges.some(id=>EDGES[id]===pkts[i].e)){pkts[i].el.remove();pkts.splice(i,1);}};
  renderTopo();
  const ns='http://www.w3.org/2000/svg',group=document.createElementNS(ns,'g');group.id='agentNodeTopology';topo.append(group);
  const routes=document.createElementNS(ns,'g');routes.setAttribute('aria-hidden','true');group.append(routes);
  const frame=document.createElementNS(ns,'foreignObject');for(const [name,value] of Object.entries({x:373,y:63,width:128,height:400}))frame.setAttribute(name,value);frame.classList.add('ap-topology');group.append(frame);
  const column=document.createElement('div');column.className='ap-column';column.setAttribute('aria-label','后台 Agent 节点');frame.append(column);
  // Structural links only. Measure in the SVG's own coordinate system, including the scroll gutter.
  function drawRoutes(){
    const matrix=topo.getScreenCTM();
    if(!matrix || !column.getClientRects().length)return;
    const inverse=matrix.inverse();
    const localRadius=parseFloat(getComputedStyle(topo).getPropertyValue('--ag-r'))/matrix.a;
    if(Number.isFinite(localRadius))column.style.setProperty('--ag-svg-r',localRadius+'px');
    const origin=(x,y)=>new DOMPoint(x,y).matrixTransform(inverse);
    const port=(id,side)=>{
      const box=NODE_EL[id].g.querySelector('.box').getBoundingClientRect();
      return origin(box[side],box.top+box.height/2);
    };
    const gate=port('gate','right'),judge=port('judge','left');
    if(!Number.isFinite(gate.x+gate.y+judge.x+judge.y))return;
    const viewport=column.getBoundingClientRect();
    const paths=document.createDocumentFragment();
    const curve=(a,b)=>{
      const mid=(a.x+b.x)/2;
      return 'M'+a.x+','+a.y+' C'+mid+','+a.y+' '+mid+','+b.y+' '+b.x+','+b.y;
    };
    for(const card of column.querySelectorAll('.ap-card')){
      const box=card.getBoundingClientRect();
      const start=Math.max(viewport.top,box.top),end=Math.min(viewport.bottom,box.bottom);
      // A pair of links follows each visible card even when its center is clipped.
      if(end-start<1 || !box.width)continue;
      const y=(start+end)/2;
      const left=origin(box.left,y),right=origin(box.right,y);
      // If only the rounded end remains in view, connect at the curve, not its empty bounding corner.
      if(start>box.top || end<box.bottom){
        const style=getComputedStyle(card);
        const radius=Math.min(parseFloat(style.borderTopLeftRadius)||0,box.width/(2*matrix.a),box.height/(2*matrix.d));
        const depth=Math.abs(origin(box.left,start).y-left.y);
        if(depth<radius){
          const shape=/^superellipse\(([\d.]+)\)$/.exec(style.getPropertyValue('corner-top-left-shape'));
          const power=shape?2**Number(shape[1]):2;
          const inset=radius*(1-(1-(1-depth/radius)**power)**(1/power));
          left.x+=inset;
          right.x-=inset;
        }
      }
      const route=document.createElementNS(ns,'path');
      route.setAttribute('d',curve(gate,left)+' '+curve(right,judge));
      route.setAttribute('class',card.classList.contains('ap-enabled')?'ap-structure':'ap-structure ap-off');
      paths.append(route);
    }
    routes.replaceChildren(paths);
  }
  column.addEventListener('scroll',drawRoutes,{passive:true});
  window.addEventListener('resize',drawRoutes);
  if(typeof ResizeObserver!=='undefined'){
    const resize=new ResizeObserver(drawRoutes);
    resize.observe(topo);
    resize.observe(column);
  }
  const title=topo.closest('.panel')?.querySelector('.panel-head h2');if(title)title.textContent='实时架构拓扑 · 后台节点可管理';
  const flow=topo.closest('.panel')?.querySelector('.flow');if(flow)flow.textContent='审查和协作只派给这里开启并通过测试的节点。没有默认名单。';
  function element(tag,text,parent){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(parent)parent.append(n);return n;}
  function action(parent,text,fn,cls){const b=element('button',text,parent);b.type='button';b.className=cls;b.addEventListener('click',async()=>{b.disabled=true;try{await fn();}catch(error){pool.report(error);}finally{b.disabled=false;}});return b;}
  pool.watch((state,writable)=>{
    // Avoid interrupting focused node controls during the five-second refresh.
    const signature=JSON.stringify(state?.nodes)+':'+writable;if(column.dataset.signature===signature)return;column.dataset.signature=signature;
    const focused=document.activeElement,focusId=focused?.dataset.nodeId,focusRole=focused?.getAttribute('role'),scroll=column.scrollTop;
    column.replaceChildren();
    const nodes=state?.nodes.filter(n=>!n.removed)||[],enabled=nodes.filter(n=>n.enabled).length;
    element('p',state?enabled+' 开启 / '+nodes.length+' 节点 · 本机':'节点服务未连接',column).className='ap-caption';
    if(state && nodes.length===0)element('p','当前开启并通过测试的独立审查节点不足 2 个，这次不派审查。请先添加节点。',column).className='ap-caption';
    const retest = nodes.filter(n => n.enabled && n.readiness?.reason === 'test_required'
      && n.readiness.retest_reason === 'runner_changed');
    if(retest.length) element('p', '执行器已变化，以下节点需重新测试运行（可能消耗额度）：'
      +retest.map(n=>n.name).join('、'), column).className='ap-caption';
    function qualification(node){
      const waiting=node.interface==='tmux' && node.tmux_jobs?.some(j=>j.status==='waiting_user_agent');
      if(!node.enabled) return waiting?'已关闭 · 等待用户/Agent':'已关闭';
      if(node.interface==='tmux') return waiting?'等待用户/Agent':'用户在场 · 仅协作';
      const r=node.readiness;
      if(r?.reason==='cooldown') return '冷却中 · 可重测';
      if(r?.ready) return '已测试 · 可直接运行';
      if(r?.retest_reason==='login_check_required') return '上次测试提示核对登录';
      if(r?.retest_reason==='runner_changed') return '执行器变化 · 需重测';
      if(r?.retest_reason==='spec_changed') return '设置变化 · 需重测';
      return '待测试 / 需接线';
    }
    for(const node of nodes){
      const card=element('div',undefined,column);card.className='ap-card'+(node.enabled?' ap-enabled':'');card.dataset.nodeId=node.node_id;
      const main=action(card,'',()=>pool.open(node),'ap-node-main');main.dataset.nodeId=node.node_id;main.setAttribute('aria-label','设置 '+node.name);main.title=node.name+' · '+node.agent+' · '+(node.model||(node.interface==='cli'?('未登记模型'):'模型未登记'));element('strong',node.name,main);element('span',node.model||(node.interface==='cli'?('未登记模型'):'模型未登记'),main);
      element('span',qualification(node),main);
      const toggle=action(card,'',()=>pool.toggle(node),'ap-toggle');toggle.dataset.nodeId=node.node_id;toggle.setAttribute('role','switch');toggle.setAttribute('aria-label','启用 '+node.name);toggle.setAttribute('aria-checked',String(node.enabled));toggle.title=node.enabled?'关闭节点':'开启节点';toggle.disabled=!writable;
    }
    action(column,'＋ 添加节点',()=>pool.add(),'ap-add').disabled=!writable;
    action(column,'派工审查',()=>pool.dispatch(),'ap-add').disabled=!writable;
    action(column,'管理 / 已移除 '+(state?.nodes.filter(n=>n.removed).length||0),()=>pool.manage(),'ap-manage');
    column.scrollTop=scroll;
    drawRoutes();
    if(focusId)for(const control of column.querySelectorAll('button[data-node-id]'))if(control.dataset.nodeId===focusId&&control.getAttribute('role')===focusRole){control.focus();break;}
  });
})();
