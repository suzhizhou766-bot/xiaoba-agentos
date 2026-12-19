"""User-managed Agent resources, stored alongside immutable review identities.

Lifecycle metadata never edits a frozen task, deletes history, changes client
credentials, or imports executable code from a web-supplied entry point.
"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from .store import Conflict, canonical, digest
from .cli_identity import TYPES, agent_type, entry_warning, source_family
from xiaoba_agentos.pool_dispatch import WORKBUDDY_RETIRED_MESSAGE
from xiaoba_agentos.validation_evidence import independence_key


def node_state(source):
    value = source.get('node')
    if value is None:
        return {'version':1,'revision':0,'enabled':True,'removed':False,
                'name':source['reviewer_id'],'agent':source['reviewer_id'],
                'interface':None,'entry':None,'model':None,'legacy':True}
    if (not isinstance(value,dict) or value.get('version') != 1
            or type(value.get('revision')) is not int or value['revision'] < 1
            or type(value.get('enabled')) is not bool or type(value.get('removed')) is not bool):
        raise ValueError('Agent节点状态格式异常')
    return dict(value)


def require_enabled(source):
    state = node_state(source)
    if state['removed'] or not state['enabled']:
        raise ValueError('Agent节点已移除或停用，不能接收新的任务或调用')
    return state


def resource_plan(source):
    state = require_enabled(source)
    if state.get('interface') == 'tmux':
        raise ValueError('tmux上下文不隔离，只能作为协作员，不能独立审查')
    if not state.get('entry'):
        return None  # Existing four-field sources retain their old contract.
    return (
        {k: state[k] for k in ('revision', 'name', 'agent', 'interface', 'entry', 'model')}
        | ({'agent_type': state['agent_type']} if 'agent_type' in state else {})
        | ({'reasoning_effort': state['reasoning_effort']} if 'reasoning_effort' in state else {})
        | {'node_id': source['reviewer_id'], 'source_ref': source['source_ref']}
    )


def independence(source):
    """独立性键：入口程序＋模型。旧四字段来源没有模型资料，仍只看 source_ref。

    只读节点资料，不要求节点仍在开启状态：已冻结的任务卡和已交回执仍要核对。
    """
    state = node_state(source)
    if state.get('interface') == 'tmux':
        raise ValueError('tmux上下文不隔离，不计入独立审查')
    identity = source['source_ref']
    model = state.get('model') if state.get('entry') else None
    if state.get('interface') == 'cli' and state.get('entry'):
        kind = agent_type(state)
        identity = 'cli:'+source_family(kind) if kind != 'other' else str(Path(state['entry']).resolve())
        # DSH 不收模型参数，节点里的模型文字不影响实际调用，不能拿它凑独立。
        if kind == 'dsh':model = None
    return independence_key(identity, model)


# 用户 2026-11-01 要求节点可修改。节点ID、角色、调用方式是不可改的身份字段。
NODE_FIELDS = ('name', 'agent', 'entry', 'model')
OPTIONAL_FIELDS = ('agent_type', 'no_progress_seconds', 'reasoning_effort')
MAX_NO_PROGRESS_SECONDS = 86400
TMUX_FIELDS = ('tmux_session', 'working_directory')
# 卡 66：思考强度只传给已核实参数名的 CLI；白名单只在核心 gateway.CLI_REASONING_EFFORTS 声明一次。
from xiaoba_agentos.gateway import CLI_REASONING_EFFORTS
REASONING_EFFORT = {kind: frozenset(values) for kind, values in CLI_REASONING_EFFORTS.items()}


def entry_identity(clean):
    """The entry program behind source_ref: one service, one identity."""
    interface, entry = clean['interface'], clean['entry']
    if interface == 'tmux':
        if not Path(entry).is_absolute():raise ValueError('CLI入口需要绝对路径')
        return entry
    if interface == 'web':
        url = urlsplit(entry)
        from urllib.parse import parse_qsl
        credential_fields={'token','key','api_key','password','authorization','cookie','session'}
        if (url.scheme not in {'https','http'} or not url.netloc or url.username or url.password or url.fragment
                or any(k.casefold() in credential_fields for k,v in parse_qsl(url.query))):
            raise ValueError('Web入口需要不含登录材料的HTTP地址')
        # One service and its conversation URLs share one entry program;
        # independence adds the model on top of it (see independence()).
        return url.scheme.lower()+'://'+url.netloc.lower()
    if interface == 'cli':
        path = Path(entry)
        if not path.is_absolute():
            raise ValueError('CLI入口请填写程序的绝对路径，不填写shell命令')
        kind = agent_type(clean)
        return 'cli:'+source_family(kind) if kind != 'other' else str(path.resolve())
    return entry.casefold()


def validate_node(value):
    """The one registration check, shared by add and edit; never a second copy."""
    tmux = value.get('interface') == 'tmux'
    fields = {'node_id','name','agent','kind','interface','entry','model'}
    if tmux:fields |= set(TMUX_FIELDS)
    if set(value) - set(OPTIONAL_FIELDS) != fields:
        raise ValueError('请填写节点名称、Agent、角色、调用方式、入口及模型')
    for key in ('node_id','name','agent','entry','model'):
        if not isinstance(value[key],str) or (not value[key].strip() and not (key == 'model' and value.get('interface') == 'cli')) or len(value[key]) > 2048 or any(c in value[key] for c in '\r\n\0'):
            raise ValueError('节点字段不完整或格式异常：'+key)
    if len(value['node_id']) > 128 or value['kind'] not in ({'collaborator'} if tmux else {'dsh','peer','review','collaborate','both'}) or value['interface'] not in {'cli','desktop','web','tmux'}:
        raise ValueError('未知节点角色或调用方式')
    from xiaoba_agentos.memory import MemoryBridge
    if MemoryBridge._sensitive_reason(canonical(value)):
        raise ValueError('Agent池只登记调用资料，请勿填写密钥、令牌或登录材料')
    limit = value.get('no_progress_seconds')
    if limit is not None and (type(limit) is not int or not 1 <= limit <= MAX_NO_PROGRESS_SECONDS):
        raise ValueError('掉线时限要填 1 到 86400 之间的整数秒')
    if 'agent_type' in value and value['agent_type'] not in TYPES:
        # 卡 45：内置 WorkBuddy 引擎已退役，'workbuddy' 只为识别旧节点保留，不再列出。
        raise ValueError('未知 Agent 类型，请选择 AGY、DSH、Qoder、CodeBuddy（WorkBuddy CLI）、Codex、Claude 或其它')
    effort = value.get('reasoning_effort')
    if effort is not None:
        if not isinstance(effort, str) or not effort.strip() or len(effort) > 32 or any(c in effort for c in '\r\n\0'):
            raise ValueError('思考强度格式异常')
        kind = value.get('agent_type') or agent_type(value)
        allowed = REASONING_EFFORT.get(kind)
        if not allowed:
            raise ValueError('思考强度目前只支持 Qoder 与 CodeBuddy（WorkBuddy CLI）节点')
        if effort.strip() not in allowed:
            raise ValueError('思考强度取值不合法（'+kind+'）：'+effort.strip()+'；可选 '+', '.join(sorted(allowed)))
    clean = {k:v.strip() if isinstance(v,str) and k != 'entry' else v for k,v in value.items()}
    if effort is not None:
        clean['reasoning_effort'] = effort.strip()
    if tmux:
        from .resource_tmux import validate_session, validate_directory
        clean['tmux_session'] = validate_session(value['tmux_session'])
        clean['working_directory'] = validate_directory(value['working_directory'])
        clean['context_isolated'] = False
    return clean, entry_identity(clean), tmux


def entry_ref(interface, identity):
    return 'agent-entry:'+digest([interface,identity])


class AgentPool:
    def __init__(self, store, backends):
        self.store, self.backends = store, backends
        from .resource_tmux import TmuxChannel
        self.tmux = TmuxChannel(store)
        from .node_runtime import NodeRuntime
        self.runtime = NodeRuntime(self)

    def state(self):
        with self.store.native.read_only() as db:
            nodes = []
            for row in db.execute('SELECT data FROM ri_sources ORDER BY rowid'):
                source = json.loads(row['data'])
                state = node_state(source)
                adapter = None if state.get('interface') == 'tmux' else self.backends.adapter_for(source)
                direct = bool(adapter and (not state.get('entry') or getattr(adapter,'supports_resource_plan',False)))
                running = db.execute('SELECT count(*) FROM ri_assignments WHERE source_id=? AND running IS NOT NULL', (source['reviewer_id'],)).fetchone()[0]
                nodes.append(dict(state, node_id=source['reviewer_id'],kind=source['kind'],
                    source_ref=source['source_ref'],running=running,backend_available=direct,
                    execution_mode=getattr(adapter,'execution_mode',None),
                    pending_action=getattr(adapter,'pending_action',None),
                    agent_type=agent_type(state), entry_warning=entry_warning(state.get('entry') or ''),
                    readiness=self.runtime.readiness(db,source)))
            jobs = self.tmux.jobs(db)
            for node in nodes:
                if node.get('interface') == 'tmux':
                    node.update(execution_mode='tmux_attended', context_isolated=False, role='collaborator',
                        tmux_jobs=[self.tmux.public(j) for j in jobs.values() if j['node_id']==node['node_id']])
            chain = self.store.native.verify_event_chain_tx(db)
            waiting = [dict(row) for row in db.execute("SELECT id,status,attempts,last_error FROM tasks WHERE status IN ('pending','retry') AND last_error IS NOT NULL ORDER BY priority DESC,created_at")]
        return {'ok':True,'source':'local_database','nodes':nodes,'event_chain':chain,
                'waiting_tasks':waiting,
                'selection_scope':'open_review_tasks','client_settings_modified':False}

    def add(self, value):
        clean, identity, tmux = validate_node(value)
        if clean.get('agent_type') == 'workbuddy':
            # 卡 45：内置 WorkBuddy 引擎已退役。旧节点数据保留，新建不再提供这个类型。
            raise ValueError(WORKBUDDY_RETIRED_MESSAGE)
        source = {'reviewer_id':clean['node_id'],'kind':clean['kind'],
            'source_ref':entry_ref(clean['interface'],identity),
            'provenance':'用户在Agent池登记的调用资源；未探测或核实客户端设置',
            'node':{'version':1,'revision':1,'enabled':False,'removed':False,
                    **{k:clean[k] for k in ('name','agent','interface','entry','model')}}}
        for key in OPTIONAL_FIELDS:
            if clean.get(key) is not None:source['node'][key] = clean[key]
        if tmux:
            source['node'].update({k:clean[k] for k in (*TMUX_FIELDS,'context_isolated')})
        with self.store.transaction() as db:
            old = db.execute('SELECT data FROM ri_sources WHERE id=?', (clean['node_id'],)).fetchone()
            if old:
                existing = json.loads(old[0])
                # Retry cannot reset a node's switches or removal state.
                fields = ('name','agent','interface','entry','model') + (TMUX_FIELDS if tmux else ()) + tuple(k for k in OPTIONAL_FIELDS if clean.get(k) is not None)
                if existing['kind'] != source['kind'] or any(node_state(existing).get(k) != source['node'][k] for k in fields):
                    raise Conflict('同一节点ID已用于不同资源')
                return existing
            db.execute('INSERT INTO ri_sources VALUES (?,?)', (clean['node_id'],canonical(source)))
            self.store.native._append_event_tx(db,None,'agent_pool.added',source)
        return source

    def _require_idle(self, db, node_id, state):
        """An edit must not race work this node still owns."""
        if state.get('test_running'):
            raise Conflict('该节点正在测试，请等测试结束再修改')
        rows = db.execute('SELECT running,request_id FROM ri_assignments WHERE source_id=? AND active=1',
                          (node_id,)).fetchall()
        if any(row['running'] for row in rows):
            raise Conflict('该节点有进行中的调用，请等它结束再修改')
        for row in rows:
            # fresh() reads common and candidate_id off the row, so this cannot
            # project a single column.
            request = db.execute('SELECT * FROM ri_requests WHERE id=?', (row['request_id'],)).fetchone()
            # A settled request keeps its assignment active forever, so only an
            # unsettled one is still live work; otherwise a node that has ever
            # reviewed could never be edited again.
            # A stale request can never settle and its card can never run again.
            if request and request['state'] == 'waiting_receipts' and self.store.fresh(db,request):
                req_id = row['request_id']
                raise Conflict(
                    f'该节点仍有未结算的审查指派（请求 {req_id}），'
                    f'请打开 /open-review?request={req_id} 更换审查节点，或等本次审查结束再修改'
                )
        if state.get('interface') == 'tmux':
            from .resource_tmux import ACTIVE
            if any(job['status'] in ACTIVE and job['node_id'] == node_id for job in self.tmux.jobs(db).values()):
                raise Conflict('该节点有等待中的在场任务，请等它结束再修改')

    def edit(self, value):
        """Change a node's editable fields; its identity, role and interface stay.

        Readiness is bound to digest(spec(source)) and to the adapter identity, so
        a changed entry, model or Agent loses run qualification by itself; nothing
        here fakes that by clearing a digest. A rename keeps the qualification.
        Switches, receipts and frozen cards survive either way.
        """
        if not isinstance(value,dict) or set(value) - {'node_id','expected_revision'} - set(NODE_FIELDS) - set(TMUX_FIELDS) - set(OPTIONAL_FIELDS):
            # The per-node list below is the accurate one; tmux fields only exist
            # for tmux nodes, so this guard must not promise them to every caller.
            raise ValueError('只能修改节点资料；节点ID、角色、调用方式不能改')
        node_id, expected_revision = value.get('node_id'), value.get('expected_revision')
        if not isinstance(node_id,str) or not node_id or type(expected_revision) is not int:
            raise ValueError('需要节点ID和当前修订号')
        changes = {k:v for k,v in value.items() if k not in {'node_id','expected_revision'}}
        with self.store.transaction() as db:
            source = self.store.source(db,node_id)
            state = node_state(source)
            tmux = state.get('interface') == 'tmux'
            allowed = NODE_FIELDS + (TMUX_FIELDS if tmux else ()) + tuple(k for k in OPTIONAL_FIELDS if k in state or k in changes)
            if not changes or set(changes) - set(allowed):
                raise ValueError('可修改：名称、Agent、入口、模型'
                    + ('、会话名、工作目录' if tmux else '')
                    + '；节点ID、角色、调用方式不能改')
            if state.get('legacy'):
                raise ValueError('旧四字段来源没有节点资料，不能修改；请重新登记节点')
            if state['removed']:
                raise ValueError('节点已移除，请先恢复再修改')
            fields = {'node_id':node_id,'kind':source['kind'],'interface':state['interface'],
                      **{k:changes[k] if k in changes else state.get(k) for k in allowed}}
            # Switching away from Qoder/CodeBuddy clears effort before validation.
            if fields.get('reasoning_effort') is not None and (fields.get('agent_type') or agent_type(fields)) not in REASONING_EFFORT:
                fields['reasoning_effort'] = None
            clean, identity, _ = validate_node(fields)
            if clean.get('agent_type') == 'workbuddy' and state.get('agent_type') != 'workbuddy':
                # 卡 45：已退役的内置引擎不能再被选上；旧节点本身仍可改其它字段。
                raise ValueError(WORKBUDDY_RETIRED_MESSAGE)
            changed_entry = clean['entry'] != state['entry'] or clean.get('agent_type') != state.get('agent_type')
            after = {'source_ref':entry_ref(clean['interface'],identity) if changed_entry else source['source_ref'],
                     **{k:clean[k] for k in allowed}}
            same = after['source_ref'] == source['source_ref'] and all(state.get(k) == after[k] for k in allowed)
            if state['revision'] != expected_revision:
                # An identical retry of the edit that just landed is not a change.
                if not (same and state['revision'] == expected_revision+1):
                    raise Conflict('节点已变化，请刷新后重试')
                return source
            if same:
                return source
            self._require_idle(db,node_id,state)
            before = dict(state)
            before_ref = source['source_ref']
            if after['name'] != state['name']:
                state.setdefault('workspace_name',state['name'])  # 名字变了，目录和任务记录不搬。
            state.update({k:after[k] for k in allowed},revision=state['revision']+1)
            # Optional clears: null means remove the field so old nodes stay byte-identical.
            for key in OPTIONAL_FIELDS:
                if key in after and after[key] is None:
                    state.pop(key, None)
            # Drop effort when the node leaves a vendor that accepts it.
            if state.get('reasoning_effort') is not None and agent_type(state) not in REASONING_EFFORT:
                state.pop('reasoning_effort', None)
            source['node'] = state
            source['source_ref'] = after['source_ref']
            # Readiness fails on its own digest once spec() moves, so replacing the
            # record only stops the page from showing a result that no longer
            # applies — and a rename must not do even that. The superseded result
            # stays in agent_pool.test_finished and in this event's `before`.
            from .node_runtime import spec
            moved = digest(spec({'reviewer_id':node_id,'kind':source['kind'],
                                 'source_ref':before_ref,'node':before})) != digest(spec(source))
            if moved and before.get('test'):
                state['test'] = {'status':'invalidated','reason':'node_edited',
                                 'test_id':before['test'].get('test_id'),
                                 'message':'节点资料已修改，上一次测试结果不再适用；请重新测试运行。'}
            db.execute('UPDATE ri_sources SET data=? WHERE id=?', (canonical(source),node_id))
            self.store.native._append_event_tx(db,None,'agent_pool.edited',{
                'node_id':node_id,'before':before,'after':dict(state),
                'before_source_ref':before_ref,'after_source_ref':after['source_ref']})
        # A rebuilt adapter is what points at the new entry and model. Skipping the
        # rebuild for a rename is what keeps its qualification: a fresh AGY adapter
        # points at the new entry and model; unchanged specs keep qualification.
        if moved:
            self.backends.retire_resource(node_id)
        return source

    def change(self, node_id, expected_revision, operation, enabled=None):
        if operation not in {'toggle','remove','restore'} or type(expected_revision) is not int:
            raise ValueError('需要明确的节点动作和修订号')
        if operation == 'toggle' and type(enabled) is not bool:
            raise ValueError('启用状态必须为布尔值')
        with self.store.transaction() as db:
            source = self.store.source(db,node_id)
            state = node_state(source)
            if operation=='restore' and not state['removed']:
                return source
            target = (enabled if operation=='toggle' else False, operation=='remove')
            if operation=='restore': target=(False,False)
            if operation=='toggle' and state['removed']:
                raise Conflict('先恢复已移除的节点，再启用')
            if state['revision'] != expected_revision:
                if state['revision']==expected_revision+1 and (state['enabled'],state['removed'])==target:
                    return source  # Exact retry, not a new transition.
                raise Conflict('节点已变化，请刷新后重试')
            if (state['enabled'],state['removed'])==target:
                return source
            # O3: Validate node identity and revision BEFORE cancelling waiting
            # tmux jobs, and record the cancellation inside the same transaction.
            cancelled_jobs = self.tmux.cancel_waiting_tx(db, node_id) if operation == 'remove' else []
            before = dict(state)
            state.update(enabled=target[0],removed=target[1],revision=state['revision']+1)
            source['node']=state
            db.execute('UPDATE ri_sources SET data=? WHERE id=?', (canonical(source),node_id))
            event_payload = {
                'node_id':node_id,'before':before,'after':state,
                'running_calls':'retain existing execution and its receipt',
            }
            if operation == 'remove':
                event_payload['cancelled_tmux_jobs'] = cancelled_jobs
            self.store.native._append_event_tx(db,None,'agent_pool.'+operation,event_payload)
        if not state['enabled']:self.backends.retire_resource(node_id)
        return source
