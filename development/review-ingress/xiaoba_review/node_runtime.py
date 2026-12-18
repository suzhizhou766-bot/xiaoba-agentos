"""Ask for missing user facts; audited tests permit subsequent direct dispatch.

Resource readiness is never a human experience approval.
"""
import json
import time
from .agent_pool import independence, node_state, require_enabled, resource_plan
from .store import Conflict, canonical, digest, identifier
from xiaoba_agentos.output_hygiene import contains_non_answer_markers, detect_reasoning_leak
from xiaoba_agentos.pool_dispatch import WORKBUDDY_RETIRED_CODE, WORKBUDDY_RETIRED_MESSAGE


FIELDS = {'name':'Agent 如何命名？', 'interface':'使用哪种调用方式：CLI、桌面端还是 Web？',
          'entry':'该 Agent 的调用入口是什么？', 'model':'该 Agent 使用哪个明确模型？'}


def requested_role(seat):
    # Legacy keys remain request/response labels, never a vendor filter.
    from xiaoba_agentos.pool_dispatch import mapped_role
    return mapped_role({'review_2':'review','collaborate_2':'collaborate'}.get(seat,seat))


def role_matches(source, seat):
    from xiaoba_agentos.pool_dispatch import mapped_role
    wanted=requested_role(seat); role=mapped_role(source['kind'])
    return role==wanted or (role=='both' and wanted in {'review','collaborate'})


def spec(source):
    """What a passed test is bound to: the call itself, not the node's label.

    `name` is deliberately absent. Readiness, the mid-test change check and the
    frozen-card comparison all key off this digest, so including the name would
    take away the run qualification a rename has to keep (卡 32：只改名称不作废).
    """
    node = node_state(source)
    return {'node_id':source['reviewer_id'], 'source_ref':source['source_ref'], 'kind':source['kind'],
            **{k:node.get(k) for k in ('agent','interface','entry','model')},
            **({'agent_type':node['agent_type']} if 'agent_type' in node else {}),
            **({'reasoning_effort':node['reasoning_effort']} if 'reasoning_effort' in node else {})}


def retired_error():
    """卡 45：内置 WorkBuddy 引擎已退役；测试运行与派活都用这个错误码和提示。"""
    from .resource_agy import InteractiveError
    return InteractiveError(WORKBUDDY_RETIRED_CODE, WORKBUDDY_RETIRED_MESSAGE)


def missing_fields(node):
    return [k for k in FIELDS if not node.get(k) and not (k == 'model' and node.get('interface') == 'cli')]


def readiness(db, source, adapter_for):
    node=node_state(source)
    if node.get('removed'):return {'ready':False,'reason':'removed'}
    if not node.get('enabled'):return {'ready':False,'reason':'disabled'}
    if missing_fields(node):return {'ready':False,'reason':'missing_configuration'}
    if node.get('interface') == 'tmux':return {'ready':False,'reason':'tmux_collaborator_only'}
    if node.get('test_running'):return {'ready':False,'reason':'testing'}
    from xiaoba_agentos.pool_faults import cooldown
    blocked = cooldown(db, source['reviewer_id'])
    if blocked:
        return blocked
    adapter=adapter_for(source)
    # 卡 45：内置 WorkBuddy 引擎已退役。旧节点数据不动，这里只报退役原因。
    if getattr(adapter,'retired_message',None):return {'ready':False,'reason':WORKBUDDY_RETIRED_CODE}
    if not adapter or not getattr(adapter,'supports_resource_plan',False):
        return {'ready':False,'reason':'adapter_required'}
    if getattr(adapter,'pending_action',None):return {'ready':False,'reason':'native_confirmation_required'}
    try:identity=adapter.resource_identity()
    except (OSError,ValueError,AttributeError,TypeError):return {'ready':False,'reason':'entry_unavailable'}
    test=node.get('test',{})
    if test.get('status') != 'passed':
        if (test.get('status') == 'failed' and test.get('reason') == 'cli_not_logged_in'
                and test.get('spec_digest') == digest(spec(source))
                and test.get('runner_digest') == digest(identity)):
            return {'ready': False, 'reason': 'test_required', 'retest_reason': 'login_check_required'}
        return {'ready': False, 'reason': 'test_required'}
    if test.get('spec_digest') != digest(spec(source)):
        return {'ready': False, 'reason': 'test_required', 'retest_reason': 'spec_changed'}
    if test.get('runner_digest') != digest(identity):
        return {'ready': False, 'reason': 'test_required', 'retest_reason': 'runner_changed'}
    if not isinstance(test.get('execution_evidence'),dict) or digest(test['execution_evidence'])!=test.get('evidence_digest'):
        return {'ready':False,'reason':'test_evidence_invalid'}
    event=db.execute("SELECT payload_json FROM events WHERE event_id=? AND event_type='agent_pool.test_finished'",(test.get('event_id'),)).fetchone()
    if not event or json.loads(event[0])!={'node_id':source['reviewer_id'],'test':{k:v for k,v in test.items() if k!='event_id'}}:
        return {'ready':False,'reason':'test_evidence_invalid'}
    return {'ready':True,'reason':'tested','test_id':test['test_id'],'spec_digest':test['spec_digest']}



class NodeRuntime:
    def __init__(self, pool):
        self.pool, self.store, self.backends = pool, pool.store, pool.backends
        from .task_scoring import TaskScoring
        self.scoring = TaskScoring(self)

    def start_workday(self,user_message,message_id,required_kinds,selections=None):
        if user_message!='上班了小八助理':raise ValueError('只有用户真正发出的完整开工口令才能执行开工检测')
        if not isinstance(message_id,str) or not message_id or len(message_id)>128:raise ValueError('需要稳定的用户开工消息ID')
        if not isinstance(required_kinds,list) or not required_kinds or set(required_kinds)-{'dsh','peer','review','review_2','collaborate','collaborate_2','both'} or len(set(required_kinds))!=len(required_kinds):
            raise ValueError('需要明确当天工作链路的节点角色')
        selections=selections or {}
        if not isinstance(selections,dict) or set(selections)-set(required_kinds):raise ValueError('选择与当天链路不符')
        chosen={};questions=[];blockers=[]
        with self.store.native.read_only() as db:
            sources=[json.loads(v[0]) for v in db.execute('SELECT data FROM ri_sources')]
            for kind in required_kinds:
                candidates=[v for v in sources if role_matches(v,kind) and node_state(v).get('enabled') and not node_state(v).get('removed')]
                if kind in selections:candidates=[v for v in candidates if v['reviewer_id']==selections[kind]]
                if len(candidates)!=1:
                    questions.append({'kind':kind,'question':'请明确本次开工链路使用的已开启节点','node_ids':[v['reviewer_id'] for v in candidates]});continue
                source=candidates[0];node=node_state(source)
                chosen[kind]=source
        fingerprint=digest([required_kinds,selections])
        with self.store.transaction() as db:
            old=db.execute('SELECT * FROM ri_workday_starts WHERE message_id=?',(message_id,)).fetchone()
            if old:
                if old['plan_digest']!=fingerprint:raise Conflict('同一开工消息不能更换工作链路')
                return json.loads(old['data']) if old['data'] else {'route':'running','model_tasks_sent':0}
            db.execute('INSERT INTO ri_workday_starts VALUES (?,?,NULL)',(message_id,fingerprint))
            self.store.native._append_event_tx(db,None,'workday.started',{'message_id':message_id,'plan_digest':fingerprint})
        session=None;results=[];local_check_error=None;error_type=None
        rendered={'ok':False,'warning_code':'generation_failed','message':'开工检查未完成，台账未生成'}
        # Once the start row exists, all preparation failures must reach the
        # same durable finalization path. View failures remain warnings only.
        try:
            session=self.store.native.start_session('Asia/Shanghai')
            from xiaoba_agentos.workday_ledger import rebuild_view,local_checks,warn
            try:
                checks=local_checks(self.store.native)
                checks['selection_questions']=questions
                results=checks['nodes']
            except Exception as exc:
                checks=None;error_type=type(exc).__name__
                local_check_error='本地检查失败：'+error_type
            try:
                rendered=rebuild_view(self.store.native,checks=checks) if checks is not None else warn(self.store.native,'local_check_failed')
            except Exception:
                rendered=warn(self.store.native,'generation_failed')
        except Exception as exc:
            error_type=type(exc).__name__
            import logging
            logging.getLogger(__name__).warning('开工检查失败：%s',error_type)
        value={'route':'blocked' if error_type else 'ready','session':session,'nodes':results,'ledger':rendered,
               'model_tasks_sent':0,'work_logs_initialized':False,'automatic_retry':False,
               'experience_approval':False,'health_scope':'local_only',
               **({'error_type':error_type} if error_type else {}),
               **({'local_check_error':local_check_error} if local_check_error else {})}
        try:encoded=canonical(value)
        except Exception as exc:
            value={'route':'blocked','error_type':type(exc).__name__,'model_tasks_sent':0,
                   'work_logs_initialized':False,'automatic_retry':False,'experience_approval':False}
            encoded=canonical(value)
        with self.store.transaction() as db:
            db.execute('UPDATE ri_workday_starts SET data=? WHERE message_id=?',(encoded,message_id))
            self.store.native._append_event_tx(db,None,'workday.finished',{'message_id':message_id,'result':value})
        return value

    def workday_inputs(self,node_id,day):
        return {'node_id':node_id,'date':day,'tasks':self.scoring.inputs(node_id,day),
                'resource_inputs_collected':False,'raw_log_is_score':False}

    def execute_work(self,node_id,expected_revision,task_id,step_code,instruction,materials):
        with self.store.native.read_only() as db:
            # B20：事件链坏了不派活。先校验再调适配器，避免干完才发现坏链。
            if not self.store.native.verify_event_chain_tx(db)['ok']:
                raise Conflict('事件链校验失败，停止派工')
            source=self.store.source(db,node_id);node=require_enabled(source)
            if type(expected_revision) is not int or node['revision']!=expected_revision:raise Conflict('节点已变化，请核对当前计划')
            if node.get('interface') == 'tmux':
                # Attended work bypasses automated health probes, never review gates.
                attended = source
            else:attended = None
            if attended is None:
                check=self.readiness(db,source)
                if not check['ready']:
                    if check.get('reason')==WORKBUDDY_RETIRED_CODE:raise retired_error()
                    raise ValueError('节点尚未通过当前配置健康检测，未派发工作')
            adapter=None if attended is not None else self.backends.adapter_for(source)
            if attended is None and not callable(getattr(adapter,'run_task',None)):raise ValueError('该节点尚未接入工作文件回执')
        if attended is not None:
            return self.pool.tmux.submit(attended,task_id,step_code,instruction,materials)
        # When dispatched against a native task, record the work automatically.
        # Old external work IDs retain their workspace-only receipts.
        native_task=self.store.native.get_task(task_id)
        if not native_task:return adapter.run_task(task_id,step_code,instruction,materials)
        self.store.native.record_task_participant(task_id,node_id,'collaborator')
        run=self.store.native.start_agent_run(task_id,node_id,{'purpose':'collaboration','step_code':step_code,
            'configured_model':node.get('model'),'pool_source_ref':source['source_ref']})
        try:
            result=adapter.run_task(task_id,step_code,instruction,materials)
        except Exception as exc:
            self.store.native.finish_agent_run(run,'permanent_error',None,type(exc).__name__,0)
            raise
        self.store.native.finish_agent_run(run,result.get('status','failed'),result.get('body'),None,0)
        return result

    def preview(self, node_id):
        if not isinstance(node_id,str) or not node_id or len(node_id)>128:
            raise ValueError('需要明确的节点ID')
        with self.store.native.read_only() as db:
            source = self.store.source(db,node_id)
            if node_state(source).get('removed'):raise ValueError('节点已移除')
        adapter = self.backends.peek_resource(node_id)
        snapshot = getattr(adapter,'terminal_snapshot',None)
        return snapshot() if callable(snapshot) else {
            'supported':False,'state':'not_connected','text':'','read_only':True}

    def onboard(self, draft, kind='review'):
        if not isinstance(draft,dict) or set(draft)-set(FIELDS)-{'node_id','agent','agent_type'} or kind not in {'dsh','peer','review','collaborate','both'}:
            raise ValueError('对话配置只接受用户提供的节点名称、调用方式、入口和模型')
        from xiaoba_agentos.memory import MemoryBridge
        if MemoryBridge._sensitive_reason(canonical(draft)):
            raise ValueError('节点资料不能包含登录材料或密钥')
        for key,value in draft.items():
            if not isinstance(value,str) or len(value)>2048 or any(c in value for c in '\r\n\0'):
                raise ValueError('节点资料格式异常：'+key)
        missing = missing_fields(draft)
        if missing:
            return {'route':'ask_user','draft':draft,'kind':kind,
                    'questions':[{'field':k,'question':FIELDS[k]} for k in missing]}
        source = self.pool.add({'node_id':draft.get('node_id') or 'chat-'+digest([kind,draft])[:32], 'kind':kind,
            'agent':draft.get('agent') or draft['name'], **{k:draft.get(k,'') for k in FIELDS},
            **({'agent_type':draft['agent_type']} if 'agent_type' in draft else {})})
        return {'route':'test_required','node_id':source['reviewer_id'],
                'message':'配置已保存；在原运行总览开启节点并测试运行，测试通过后可直接调用。'}

    def readiness(self, db, source):
        return readiness(db, source, self.backends.adapter_for)

    def test_run(self, node_id, expected_revision, test_id):
        with self.store.native.read_only() as db:
            if node_state(self.store.source(db,node_id)).get('interface') == 'tmux':
                raise ValueError('用户在场节点不运行自动探针；请显式派发协作任务卡')
        if not isinstance(test_id,str) or not test_id or len(test_id)>128 or type(expected_revision) is not int:
            raise ValueError('测试需要稳定请求ID和当前节点修订号')
        with self.store.transaction() as db:
            source=self.store.source(db,node_id);node=require_enabled(source)
            if node.get('test',{}).get('test_id')==test_id and not node.get('test_running'):
                if node['test'].get('status')=='passed' and not self.readiness(db,source)['ready']:
                    raise Conflict('原测试已失效，请使用新测试请求ID')
                return node['test']
            if node.get('test_running') and node.get('test_deadline',0)>time.time():raise Conflict('该节点正在测试，请等待原测试结果')
            if node['revision']!=expected_revision:raise Conflict('节点已变化，请刷新后测试')
            adapter=self.backends.adapter_for(source)
            retired=getattr(adapter,'retired_message',None)
            if retired:return {'status':'blocked','reason':WORKBUDDY_RETIRED_CODE,'message':retired}
            if not adapter or not getattr(adapter,'supports_resource_plan',False) or not callable(getattr(adapter,'test_resource',None)):
                return {'status':'blocked','reason':'adapter_required','message':'此调用方式尚未接入受信调用器；不会把配置登记当成测试通过。'}
            try:identity=adapter.resource_identity()
            except (OSError,ValueError,AttributeError):
                return {'status':'blocked','reason':'entry_unavailable','message':'调用入口不存在或不可执行；请检查节点入口路径；未标记测试通过。'}
            plan=resource_plan(source);plan_digest=digest(spec(source))
            if node.get('test_running'):
                self.store.native._append_event_tx(db,None,'agent_pool.test_abandoned',{'node_id':node_id,'test_id':node['test_running']})
            node['test_running']=test_id;node['test_deadline']=time.time()+getattr(adapter,'test_budget_seconds',60);node['test']={'status':'running','test_id':test_id};source['node']=node
            db.execute('UPDATE ri_sources SET data=? WHERE id=?',(canonical(source),node_id))
            self.store.native._append_event_tx(db,None,'agent_pool.test_started',{'node_id':node_id,'test_id':test_id,'spec_digest':plan_digest})
        challenge=identifier();status='failed';reason='execution_failed';proof=None;evidence=None;message=None;model_tasks_sent=None;error_tail=None
        try:
            result=adapter.test_resource(plan,challenge)
            text=result.get('output')
            # 用户 2026-11-01 裁决：配置里的模型名就是实际使用的模型。连通测试只看
            # 能不能调用、能不能按挑战原文回答；回报的模型不核对，缺证据也不判失败。
            if (not isinstance(text,str) or text.strip()!=challenge or contains_non_answer_markers(text) or detect_reasoning_leak(text)
                    or not result.get('provider') or not result.get('route_source')):
                raise ValueError('测试没有按挑战原文回答，或缺少调用来源')
            if digest(adapter.resource_identity())!=digest(identity):raise ValueError('测试期间适配器代码发生变化')
            # 证据里的 model 记节点配置原值。model_verification 是旧回执字段：
            # 旧数据继续能读，新回执一律不再写。
            evidence={'provider':result['provider'],'model':plan['model'],
                      'route_source':result['route_source'],'output':result['output']}
            for key in ('model_id','model_display','model_evidence_scope','model_source','selection','session_id','turn','execution_mode','reply_source','worklog'):
                if key in result:evidence[key]=result[key]
            evidence['challenge']=challenge
            from xiaoba_agentos.memory import MemoryBridge
            if MemoryBridge._sensitive_reason(canonical(evidence)):raise ValueError('测试元数据含敏感资料，不保存')
            proof=digest(evidence);status='passed';reason='challenge_completed_configured_node'
        except Exception as exc:
            reason=type(exc).__name__
            from .resource_agy import InteractiveError
            from .agent_workspace import WorkspaceError
            if isinstance(exc,(InteractiveError,WorkspaceError)):reason=exc.code;message=exc.user_message
            elif isinstance(exc,ValueError) and str(exc).startswith('思考强度'):
                # 卡 66：思考强度不合法时把原文带回测试结果，不换成笼统的协议失败提示。
                reason='reasoning_effort_invalid';message=str(exc)
            elif isinstance(exc,ValueError):
                reason='response_invalid'
                message='入口未按节点协议或本次挑战返回；请核对 Agent 类型、调用入口、登录和模型配置。未标记测试通过，不自动重试。'
            if getattr(exc,'occupant',None):message=self.occupied_message(exc)
            model_tasks_sent=getattr(exc,'model_tasks_sent',None)
            # 卡 43：失败记录保留脱敏后的错误尾部（适配器在异常上挂好，这里只取）。
            tail=getattr(exc,'error_tail',None)
            if isinstance(tail,str) and tail.strip():error_tail=tail
            if reason in {'native_workspace_trust_required', 'permission_denied'}:status='blocked'
        with self.store.transaction() as db:
            current=self.store.source(db,node_id);node=node_state(current)
            if node.get('test_running')!=test_id:raise Conflict('测试执行权已失效')
            if node['removed'] or not node['enabled'] or node['revision']!=expected_revision or digest(spec(current))!=plan_digest:
                status='failed';reason='node_changed_during_test'
            test={'status':status,'reason':reason,'test_id':test_id,'spec_digest':plan_digest,
                  'runner_digest':digest(identity),'evidence_digest':proof,'execution_evidence':evidence if status=='passed' else None,'finished_at':time.time()}
            if message:test['message']=message
            if error_tail:test['error_tail']=error_tail
            if model_tasks_sent is not None:test['model_tasks_sent']=model_tasks_sent
            event=self.store.native._append_event_tx(db,None,'agent_pool.test_finished',{'node_id':node_id,'test':test})
            node['test']={**test,'event_id':event};node.pop('test_running',None);node.pop('test_deadline',None);node['revision']+=1;current['node']=node
            db.execute('UPDATE ri_sources SET data=? WHERE id=?',(canonical(current),node_id))
            return node['test']

    def occupied_message(self,exc):
        """Name who holds the directory; the marker's own name may be out of date."""
        with self.store.native.read_only() as db:
            row=db.execute('SELECT data FROM ri_sources WHERE id=?',(exc.occupant,)).fetchone()
        if not row:return exc.user_message
        node=node_state(json.loads(row[0]))
        return '%s占用它的节点：“%s”（%s）。不自动接管、覆盖或删除。'%(
            exc.user_message,node.get('name'),'已移除，材料保留' if node['removed'] else '未移除')

    def confirm_interactive_workspace(self,node_id,expected_revision,action_id,session_id,decision):
        if decision!='trust' or type(expected_revision) is not int:
            raise ValueError('需要用户明确确认本次原生隔离目录')
        with self.store.transaction() as db:
            source=self.store.source(db,node_id);node=require_enabled(source)
            if node['revision']!=expected_revision:raise Conflict('节点已变化，请刷新后确认')
            adapter=self.backends.adapter_for(source)
            pending=getattr(adapter,'pending_action',None)
            if not pending or pending['action_id']!=action_id or pending['session_id']!=session_id:
                raise Conflict('本次原生目录确认已失效')
            self.store.native._append_event_tx(db,None,'agent_pool.native_workspace_consent_requested',{
                'node_id':node_id,'action_id':action_id,'session_id':session_id,
                'directory':pending['directory'],'scope':'native_workspace_only','experience_approval':False})
        try:result=adapter.confirm_workspace(action_id,session_id)
        except Exception:
            with self.store.transaction() as db:
                self.store.native._append_event_tx(db,None,'agent_pool.native_workspace_consent_failed',{
                    'node_id':node_id,'action_id':action_id,'model_tasks_sent':0})
            raise
        with self.store.transaction() as db:
            current=self.store.source(db,node_id);current_node=require_enabled(current)
            if current_node['revision']!=expected_revision:raise Conflict('确认期间节点已变化；未发送模型任务')
            current_node['revision']+=1;current['node']=current_node
            db.execute('UPDATE ri_sources SET data=? WHERE id=?',(canonical(current),node_id))
            self.store.native._append_event_tx(db,None,'agent_pool.native_workspace_consent_finished',{
                'node_id':node_id,'action_id':action_id,'result':result,'experience_approval':False})
        return result

    def prepare(self, required_kinds, selections=None, task_type=None, candidate_id=None):
        if task_type is not None and (not isinstance(task_type,str) or not task_type.strip() or len(task_type)>128):raise ValueError('任务类型格式异常')
        if not isinstance(required_kinds,list) or not required_kinds or len(set(required_kinds))!=len(required_kinds) or set(required_kinds)-{'dsh','peer','review','review_2','collaborate','collaborate_2','both'}:
            raise ValueError('需要明确当前任务的节点角色')
        selections=selections or {}
        if not isinstance(selections,dict) or set(selections)-set(required_kinds):raise ValueError('节点选择与当前任务槽位不符')
        chosen={};questions=[];blockers=[];used=set();planned={}
        with self.store.native.read_only() as db:
            if not self.store.native.verify_event_chain_tx(db)['ok']:
                return {'route':'blocked','reason':'event_chain_invalid','questions':[]}
            sources=[json.loads(r[0]) for r in db.execute('SELECT data FROM ri_sources ORDER BY rowid')]
            if candidate_id is not None:
                from xiaoba_agentos.task_participants import execution_context
                task=db.execute('SELECT * FROM tasks WHERE id=?',(candidate_id,)).fetchone()
                if task is None:
                    from xiaoba_agentos.formal_review import exclusions, subject
                    subject(db,candidate_id)
                    excluded=exclusions(self.store.native,db,candidate_id)
                    if excluded is None:raise ValueError('待审查任务不存在')
                else:
                    excluded=set(execution_context(self.store.native,dict(task),db)['excluded_ids'])
                sources=[s for s in sources if s['reviewer_id'] not in excluded]
            for kind in required_kinds:
                alive=[s for s in sources if not node_state(s)['removed'] and s['reviewer_id'] not in used]
                candidates=[s for s in alive if role_matches(s,kind)]
                explicit=selections.get(kind)
                if explicit:candidates=[s for s in candidates if s['reviewer_id']==explicit]
                healthy=[s for s in candidates if self.readiness(db,s)['ready']]
                ready=[s for s in healthy if independence(s) not in {independence(v) for v in chosen.values()}]
                if healthy and not ready and chosen:
                    return {'route':'ask_user','questions':[{'field':'independent_source',
                        'question':'需要入口程序＋模型彼此独立的节点，不能用同一来源凑两票。'}],'blockers':[]}
                remaining=required_kinds[required_kinds.index(kind):]
                if kind in planned:
                    selected=next((s for s in ready if s['reviewer_id']==planned[kind]),None)
                    if selected:chosen[kind]=selected;used.add(selected['reviewer_id']);continue
                if len(ready)==1:chosen[kind]=ready[0];used.add(ready[0]['reviewer_id']);continue
                if len(ready)>1:
                    from xiaoba_agentos.task_scores import decorate_nodes,choose_pair
                    views=[{'node_id':s['reviewer_id'],'source_ref':s['source_ref'],
                            'model':node_state(s).get('model'),'independence':independence(s)} for s in ready]
                    role=requested_role(kind)
                    decorate_nodes(db,views,role='review' if role=='both' else role,manual_inputs=self.scoring.inputs)
                    same=[k for k in remaining if requested_role(k)==role]
                    pair=choose_pair(views)
                    if len(same)>=2 and not any(selections.get(k) for k in same):
                        if len(pair)<2:
                            return {'route':'ask_user','questions':[{'field':'independent_source',
                                'question':'需要入口程序＋模型彼此独立的节点，留位不能破坏独立性。'}],'blockers':[]}
                        for key,view in zip(same,pair):planned[key]=view['node_id']
                        winner=pair[0]['node_id']
                    else:
                        highest=pair[0]['weekly_score']['points']
                        winners=[v for v in views if v['weekly_score']['points']==highest]
                        winner=winners[0]['node_id'] if highest>0 and len(winners)==1 else None
                    if winner:
                        chosen[kind]=next(s for s in ready if s['reviewer_id']==winner)
                        used.add(winner);continue
                    questions.append({'kind':kind,'field':'node_id','question':'本任务使用哪个已测试节点？','options':[{'node_id':s['reviewer_id'],'name':node_state(s)['name']} for s in ready]});continue
                if not candidates:
                    questions.extend({'kind':kind,'field':k,'question':v} for k,v in FIELDS.items())
                else:
                    blockers.extend({'node_id':s['reviewer_id'],'name':node_state(s)['name'],**self.readiness(db,s)} for s in candidates)
                    missing={k for s in candidates for k in FIELDS if not node_state(s).get(k)}
                    if missing:questions.extend({'kind':kind,'field':k,'question':FIELDS[k]} for k in FIELDS if k in missing)
                    else:questions.append({'kind':kind,'field':'readiness','question':'当前节点尚不可直接运行，请在运行总览开启并完成测试；只补处理列出的缺项。'})
            if len(chosen)==len(required_kinds):
                if len({independence(s) for s in chosen.values()})!=len(chosen):
                    return {'route':'ask_user','questions':[{'field':'independent_source','question':'需要不同入口程序的后台节点：同一入口换模型算两个，改名称或换会话不算。'}],'blockers':[]}
                return {'route':'run','questions':[],'selections':{k:s['reviewer_id'] for k,s in chosen.items()}}
        return {'route':'ask_user','questions':questions,'blockers':blockers,'selections':{k:s['reviewer_id'] for k,s in chosen.items()}}
