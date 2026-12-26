"""Module for the existing Xiaoba monitoring HTTP kernel and its CSRF guards."""
import json
import uuid
from pathlib import Path
import threading

from monitor_core.modules import Module
from monitor_core.web import Response, Route
from .store import Conflict


class OpenReviewModule(Module):
    id, title = 'open-review', '开放审查'

    def __init__(self, ctx, store, inbox, backends):
        super().__init__(ctx)
        self.store, self.inbox, self.backends = store, inbox, backends
        from .agent_pool import AgentPool
        self.pool = AgentPool(store,backends)
        self.stopping = threading.Event()
        self.thread = None

    def guardrail_report(self):
        from .guardrails import active
        return active(self.ctx)

    def routes(self):
        return [Route('GET', '/agent-pool.js', self.pool_script, 'page'),
                Route('GET', '/agent-pool.css', self.pool_style, 'page'),
                Route('GET', '/agent-pool-native.js', self.pool_native, 'page'),
                Route('GET', '/api/agent-pool/state', lambda req: (200,self.pool.state()), 'read'),
                Route('POST', '/api/agent-pool/preview', self.terminal_preview, 'write'),
                Route('POST', '/api/agent-pool/nodes', lambda req: self.perform(lambda: self.pool.add(req.json())), 'write'),
                Route('POST', '/api/agent-pool/edit', lambda req: self.perform(lambda: self.pool.edit(req.json())), 'write'),
                Route('POST', '/api/agent-pool/toggle', lambda req: self.perform(lambda: self.pool.change(**req.json(),operation='toggle')), 'write'),
                Route('POST', '/api/agent-pool/remove', lambda req: self.perform(lambda: self.pool.change(**req.json(),operation='remove')), 'write'),
                Route('POST', '/api/agent-pool/restore', lambda req: self.perform(lambda: self.pool.change(**req.json(),operation='restore')), 'write'),
                Route('POST', '/api/agent-pool/onboard', lambda req: self.perform(lambda: self.pool.runtime.onboard(**req.json())), 'write'),
                Route('POST', '/api/agent-pool/prepare', lambda req: self.perform(lambda: self.pool.runtime.prepare(**req.json())), 'write'),
                Route('POST', '/api/agent-pool/test', lambda req: self.perform(lambda: self.pool.runtime.test_run(**req.json())), 'write'),
                Route('POST', '/api/agent-pool/workday-start', lambda req: self.perform(lambda: self.pool.runtime.start_workday(**req.json())), 'write'),
                Route('POST', '/api/agent-pool/tmux-cancel', lambda req: self.perform(lambda: self.pool.tmux.cancel(**req.json())), 'write'),
                Route('POST', '/api/agent-pool/work', lambda req: self.perform(lambda: self.pool.runtime.execute_work(**req.json())), 'write'),
                Route('POST', '/api/agent-pool/workday-inputs', lambda req: self.perform(lambda: self.pool.runtime.workday_inputs(**req.json())), 'write'),
                Route('POST', '/api/agent-pool/task-assess', lambda req: self.perform(lambda: self.pool.runtime.scoring.assess(**req.json())), 'write'),
                Route('POST', '/api/agent-pool/weekly-scores', lambda req: self.perform(lambda: self.pool.runtime.scoring.weekly(**req.json())), 'write'),
                Route('POST', '/api/agent-pool/interactive-confirm', lambda req: self.perform(lambda: self.pool.runtime.confirm_interactive_workspace(**req.json())), 'write'),
                Route('POST', '/api/agent-pool/dispatch', self.dispatch, 'write'),
                Route('GET', '/api/agent-pool/value-review-queue', self.value_review_queue, 'read'),
                Route('POST', '/api/agent-pool/value-review-dispatch', self.value_review_dispatch, 'write'),
                Route('GET', '/open-review', self.page, 'page'),
                Route('GET', '/open-review.js', self.script, 'page'),
                Route('GET', '/open-review-native.js', self.native_script, 'page'),
                Route('GET', '/api/open-review/materials', self.materials, 'read'),
                Route('GET', '/api/open-review/state', self.state, 'read'),
                Route('POST', '/api/open-review/revision-host-plan', self.revision_host_plan, 'write'),
                Route('POST', '/api/open-review/revision-host-receipt', self.revision_host_receipt, 'write'),
                Route('POST', '/api/open-review/revision-resubmit', self.revision_resubmit, 'write'),
                Route('POST', '/api/open-review/revision-body', self.revision_body, 'write'),
                Route('POST', '/api/open-review/formal-call', self.formal_call, 'write'),
                Route('POST', '/api/open-review/sources', self.sources, 'write'),
                Route('POST', '/api/open-review/requests', self.create, 'write'),
                Route('POST', '/api/open-review/receipts', self.receive, 'write'),
                Route('POST', '/api/open-review/manual/prepare', self.manual_prepare, 'write'),
                Route('POST', '/api/open-review/manual/sent', self.manual_sent, 'write'),
                Route('POST', '/api/open-review/manual/check', self.manual_check, 'write'),
                Route('POST', '/api/open-review/manual/paste', self.manual_paste, 'write'),
                Route('POST', '/api/open-review/attest', self.attest, 'write'),
                Route('POST', '/api/open-review/replace', self.replace, 'write'),
                Route('POST', '/api/open-review/run', self.run, 'write'),
                Route('POST', '/api/open-review/retry', self.retry, 'write'),
                Route('POST', '/api/open-review/validation/resume', self.validation_resume, 'write'),
                Route('POST', '/api/open-review/validation/diff', self.validation_diff, 'write')]

    def page(self, req):
        source = Path(__file__).with_name('page.html').read_text()
        source = source.replace('__TOKEN__', self.ctx.page_token)
        return Response(200, source.encode(), 'text/html; charset=utf-8', csp="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'")

    def script(self, req):
        return Response(200, Path(__file__).with_name('page.js').read_bytes(), 'text/javascript; charset=utf-8')

    @staticmethod
    def mount_pool(response, page_token):
        if response.code == 200 and b'id="topo"' in response.body:
            fragment = Path(__file__).with_name('agent-pool.html').read_bytes().replace(b'__TOKEN__',page_token.encode())
            response.body = response.body.replace(b'</body>',
                b'<link rel="stylesheet" href="/agent-pool.css">' + fragment +
                b'<script src="/agent-pool.js"></script><script src="/agent-pool-native.js"></script></body>',1)
        return response

    def pool_script(self, req):
        return Response(200,Path(__file__).with_name('agent-pool.js').read_bytes(),'text/javascript; charset=utf-8')

    def terminal_preview(self, req):
        data = req.json()
        if set(data) != {'node_id'}:raise ValueError('终端预览只接受节点ID，不接受输入或命令')
        return 200, {'ok':True,'preview':self.pool.runtime.preview(data['node_id'])}

    def pool_style(self, req):
        return Response(200,Path(__file__).with_name('agent-pool.css').read_bytes(),'text/css; charset=utf-8')

    def pool_native(self, req):
        return Response(200,Path(__file__).with_name('agent-pool-native.js').read_bytes(),'text/javascript; charset=utf-8')

    def native_script(self, req):
        return Response(200, Path(__file__).with_name('native-center.js').read_bytes(), 'text/javascript; charset=utf-8')

    def materials(self, req):
        return 200, {'ok': True, **self.store.decision_materials(with_context=True)}

    def state(self, req):
        # 监看页面刷新时自动收取桌面节点已写完的文件回执（小八自动收）。
        self.store.collect_manual_receipts()
        # 卡 75C-r2：投影读路径有界补登记（待登记选取有界、跳过库内死信；
        # 无待办时不取写锁，有待办时写事务仍做全链校验）。
        self.store.recover_pending_references()
        return 200, {'ok': True, 'inbox_online': self.inbox.online, **self.store.state()}

    def perform(self, action):
        try:
            value = action()
            self.store.deliver(self.inbox)
            # 写路径收尾同样有界重放，覆盖瞬时 flush 失败而无需等进程重启。
            self.store.recover_pending_references()
            return 200, {'ok': True, 'result': value}
        except Conflict as exc:
            return 409, {'ok': False, 'error': str(exc)}
        except (ValueError, KeyError, TypeError) as exc:
            return 400, {'ok': False, 'error': str(exc)}

    def revision_host_plan(self, req):
        data=req.json()
        def action():
            plan=self.store.create_host_plan(data['request_id'],data['plan_id'],user_chose_host=data.get('user_chose_host') is True)
            for assignment in plan['assignments']:
                if not any(r['assignment_id']==assignment['id'] for r in plan['receipts']):
                    self.backends.execute(assignment['id'],require_test=True)
            return plan
        return self.perform(action)

    def revision_host_receipt(self, req):
        from xiaoba_agentos.formal_review import submit_host_review
        data=req.json()
        return self.perform(lambda: submit_host_review(self.store.native,data['request_id'],data['receipt'],
            user_chose_host=data.get('user_chose_host') is True))

    def revision_resubmit(self, req):
        from xiaoba_agentos.formal_review import resubmit
        data=req.json()
        return self.perform(lambda: resubmit(self.store.native,data['request_id'],data['application_id'],data['draft']))

    def revision_body(self, req):
        from xiaoba_agentos.formal_review import submit_draft
        data=req.json()
        return self.perform(lambda: submit_draft(self.store.native,data['request_id'],data['draft']))

    def formal_call(self, req):
        from xiaoba_agentos.formal_review import record_call
        data=req.json()
        return self.perform(lambda: record_call(self.store.native,data['source_task_id'],data['source_sha256']))

    def prepare_revisions(self):
        """No model call in the timer. Review dispatch uses the existing pool API."""
        from xiaoba_agentos.formal_review import items
        import uuid
        outcomes=[]
        for item in items(self.store.native):
            if item['entry_type']!='reuse_change' or item['status']!='awaiting_review' or not item['hash_matches']: continue
            rid=str(uuid.uuid5(uuid.NAMESPACE_URL,item['task_id']+item['evidence_sha256']))
            with self.store.native.read_only() as db:
                existing=db.execute('SELECT * FROM ri_requests WHERE id=?',(rid,)).fetchone()
                assignments=[dict(v) for v in db.execute('SELECT * FROM ri_assignments WHERE request_id=? AND active=1',(rid,))] if existing else []
            if not existing:
                planned=self.pool.runtime.prepare(['review','review_2'],candidate_id=item['task_id'])
                if planned['route']!='run':
                    outcomes.append({'request_id':item['task_id'],**planned}); continue
                pair=planned['selections']
                request=self.store.create(item['task_id'],pair['review'],pair['review_2'],
                    '复用改动：核对完整修订稿、源版本、真实任务与改动三项；不代用户批准',
                    [{'ref':item['draft']['path'],'sha256':item['evidence_sha256']}],request_id=rid,
                    dsh_channel='backend_adapter',peer_channel='backend_adapter',review_type='reuse_change')
                assignments=request['assignments']
            statuses=[]
            for assignment in assignments:
                aid=assignment['id']
                with self.store.transaction() as db:
                    latest=db.execute('SELECT status,attestation FROM ri_receipts WHERE assignment_id=? ORDER BY rowid DESC LIMIT 1',(aid,)).fetchone()
                    if latest and latest['status']=='valid' and latest['attestation']:
                        statuses.append('qualified'); continue
                    history=[json.loads(v[0]) for v in db.execute("SELECT payload_json FROM events WHERE event_type='memory.formal_dispatch_attempt' AND json_extract(payload_json,'$.assignment_id')=? ORDER BY sequence",(aid,))]
                    starts=[v for v in history if v['phase']=='started']
                    # Old requests may already have a first backend attempt.
                    old_attempts=db.execute("SELECT count(*) FROM events WHERE event_type='open_review.backend_started' AND json_extract(payload_json,'$.assignment_id')=?",(aid,)).fetchone()[0]
                    attempts=max(len(starts),old_attempts)
                    old_hard=db.execute("SELECT 1 FROM events WHERE event_type='open_review.backend_failed' AND json_extract(payload_json,'$.assignment_id')=? LIMIT 1",(aid,)).fetchone()
                    legacy_unknown=existing and not history and (old_hard or not latest)
                    if (legacy_unknown or attempts>=2 or (history and history[-1]['phase'] in {'started','hard_failure'})
                            or db.execute('SELECT running FROM ri_assignments WHERE id=?',(aid,)).fetchone()[0]):
                        statuses.append('manual_required'); continue
                    attempt=attempts+1
                    payload={'request_id':item['task_id'],'request_version':rid,'draft_sha256':item['evidence_sha256'],
                             'assignment_id':aid,'attempt':attempt,'phase':'started'}
                    self.store.native._append_event_tx(db,item['source_task_id'],'memory.formal_dispatch_attempt',payload)
                try:
                    self.backends.execute(aid,require_test=True)
                except Exception as exc:
                    phase='hard_failure'
                else:
                    with self.store.native.read_only() as db:
                        latest=db.execute('SELECT status,attestation FROM ri_receipts WHERE assignment_id=? ORDER BY rowid DESC LIMIT 1',(aid,)).fetchone()
                    phase='qualified' if latest and latest['status']=='valid' and latest['attestation'] else 'soft_failure'
                with self.store.transaction() as db:
                    self.store.native._append_event_tx(db,item['source_task_id'],'memory.formal_dispatch_attempt',dict(payload,phase=phase))
                statuses.append('qualified' if phase=='qualified' else 'retry_pending' if phase=='soft_failure' and attempt<2 else 'manual_required')
            status='manual_required' if 'manual_required' in statuses else 'retry_pending' if 'retry_pending' in statuses else 'qualified'
            with self.store.transaction() as db:
                previous=db.execute("SELECT payload_json FROM events WHERE event_type='memory.formal_dispatch_status' AND json_extract(payload_json,'$.request_version')=? ORDER BY sequence DESC LIMIT 1",(rid,)).fetchone()
                payload={'request_id':item['task_id'],'request_version':rid,'draft_sha256':item['evidence_sha256'],'dispatch_status':status}
                if not previous or json.loads(previous[0])!=payload:
                    self.store.native._append_event_tx(db,item['source_task_id'],'memory.formal_dispatch_status',payload)
            outcomes.append({'request_id':item['task_id'],'route':status})
        return outcomes

    def sources(self, req):
        return self.perform(lambda: self.store.register_source(req.json()))

    def create(self, req):
        data=req.json()
        def action():
            if 'value_review' in data:
                raise ValueError('价值评分只能从待价值评分队列专用派工')
            if 'contract_version' in data:
                raise ValueError('接口不再接受 contract_version；第 1 版只留给已存在的任务卡')
            task_type=data.pop('task_type',None)
            if not data.get('dsh_id') or not data.get('peer_id'):
                prepared=self.pool.runtime.prepare(['review','review_2'],
                    {role:data[key] for role,key in [('review','dsh_id'),('review_2','peer_id')] if data.get(key)},task_type,candidate_id=data.get('candidate_id'))
                if prepared['route']!='run':return prepared
                data['dsh_id']=prepared['selections']['review'];data['peer_id']=prepared['selections']['review_2']
            review_type = data.get('review_type')
            if not review_type:
                raise ValueError('创建审查任务卡必须指定审查类型 (review_type)')
            if review_type not in {'new_experience', 'revalidation', 'reuse_change'}:
                raise ValueError('未知审查类型')
            return self.store.create(**data)
        return self.perform(action)

    def dispatch(self, req):
        data=req.json()
        def action():
            if 'contract_version' in data:
                raise ValueError('接口不再接受 contract_version；第 1 版只留给已存在的任务卡')
            if set(data)-{'candidate_id','scope','evidence','request_id','selections','task_type','review_type','duplicate_of'} or not data.get('request_id'):
                raise ValueError('直接运行需要稳定任务请求ID、候选、范围和证据')
            review_type = data.get('review_type')
            if not review_type:
                raise ValueError('派工必须指定审查类型 (review_type)')
            if review_type not in {'new_experience', 'revalidation', 'reuse_change'}:
                raise ValueError('未知审查类型')
            selected=data.get('selections') or {}
            selected={ {'dsh':'review','peer':'review_2'}.get(k,k):v for k,v in selected.items() }
            prepared=self.pool.runtime.prepare(['review','review_2'],selected,data.get('task_type'),candidate_id=data.get('candidate_id'))
            if prepared['route']!='run':return prepared
            selected=prepared['selections']
            request=self.store.create(data['candidate_id'],selected['review'],selected['review_2'],data['scope'],data['evidence'],
                request_id=data['request_id'],dsh_channel='backend_adapter',peer_channel='backend_adapter',
                review_type=review_type, duplicate_of=data.get('duplicate_of'))
            # R4: Reconcile existing valid receipts, orphaned dead-PID claims, and pending outbox first.
            self.store.reconcile_request(request['id'], inbox=self.inbox)
            request=self.store.get(request['id'])
            # Existing successful receipts are retained on exact request retries.
            for assignment in request['assignments']:
                if not assignment['active']:continue
                if any(r['assignment_id']==assignment['id'] and r['status']=='valid' for r in request['receipts']):continue
                self.backends.execute(assignment['id'],require_test=True)
            return {'route':'completed','questions':[],'request':self.store.get(request['id'])}
        return self.perform(action)

    @staticmethod
    def _project_value_queue_item(item):
        """O10: Preserve safe queue diagnostics and explicit allowed actions for HTTP/UI."""
        from xiaoba_agentos.recovery import sanitize_diagnostic_text
        queue_status = item.get('queue_status') or 'awaiting_value_review'
        raw_error = item.get('queue_error')
        queue_error = sanitize_diagnostic_text(str(raw_error))[:300] if raw_error else None
        dispatch = dict(item.get('dispatch') or {'status': 'not_started', 'request_id': None, 'reason': ''})
        if dispatch.get('reason'):
            dispatch['reason'] = sanitize_diagnostic_text(str(dispatch['reason']))[:300]
        if (queue_status == 'blocked_event' or dispatch.get('block_code') == 'binding_invalidated'
                or not item.get('task_id') or not item.get('candidate_sha256')):
            allowed_actions = []
        elif dispatch.get('status') == 'needs_info':
            allowed_actions = ['view_review'] if dispatch.get('request_id') else []
        else:
            allowed_actions = ['dispatch']
        return {
            'task_id': item['task_id'],
            'candidate_sha256': item['candidate_sha256'],
            'reason': item['reason'],
            'queue_status': queue_status,
            'queue_error': queue_error,
            'allowed_actions': allowed_actions,
            'dispatch': dispatch,
        }

    def value_review_queue(self, req):
        try:
            from xiaoba_agentos.value_queue import dispatch_in_progress, value_dispatch_request_id
            items = [self._project_value_queue_item(row) for row in self.store.native.value_review_queue()]
            for item in items:
                if 'dispatch' in item['allowed_actions']:
                    rid = value_dispatch_request_id(item['task_id'], item['candidate_sha256'])
                    if dispatch_in_progress(self.store.native, rid):
                        item.update(in_progress=True, allowed_actions=[])
            return 200, {'ok': True, 'items': items}
        except Exception as exc:
            return 503, {'ok': False, 'error': str(exc)}

    def value_review_dispatch(self, req):
        data = req.json()
        if (not isinstance(data, dict) or set(data) != {'candidate_id', 'candidate_sha256'}
                or not isinstance(data.get('candidate_id'), str)
                or not isinstance(data.get('candidate_sha256'), str)):
            return 400, {'ok': False, 'error': '需要候选 task_id 和当前正文哈希'}

        from .store import BindingUnavailable
        from xiaoba_agentos.value_queue import value_dispatch_guard, value_dispatch_request_id
        candidate_id = data['candidate_id']
        candidate_sha256 = data['candidate_sha256']
        request_id = value_dispatch_request_id(candidate_id, candidate_sha256)

        def action():
            from xiaoba_agentos.recovery import sanitize_diagnostic_text
            items = self.store.native.value_review_queue()
            item = next((row for row in items if row['task_id'] == candidate_id
                         and row['candidate_sha256'] == candidate_sha256), None)
            if item is None:
                raise ValueError('候选已变化或不在待价值评分队列，请刷新')
            if item.get('queue_status') == 'blocked_event':
                reason = sanitize_diagnostic_text(str(item.get('queue_error') or '待评分事件异常，需人工核对'))[:300]
                return {'route': 'blocked_event', 'request_id': None, 'reason': reason}
            if item['dispatch'].get('block_code') == 'binding_invalidated':
                return {'route': 'blocked', 'request_id': request_id, 'state': 'stale',
                        'reason': item['dispatch']['reason']}
            if item['dispatch']['status'] == 'needs_info':
                return {'route': 'needs_info', 'request_id': request_id, 'reason': item['dispatch']['reason']}
            # Consult the durable assignment before announcing another attempt.
            # Leave dead owners to the existing crash-recovery path below.
            with self.store.native.read_only() as db:
                db.execute('BEGIN')
                claims = db.execute(
                    'SELECT id, running FROM ri_assignments WHERE request_id=? AND active=1 AND running IS NOT NULL',
                    (request_id,),
                ).fetchall()
                for claim in claims:
                    from .store import _is_pid_alive
                    _, start = self.store.latest_backend_start_tx(db, claim['id'])
                    pid = (start or {}).get('pid')
                    if (start and start.get('attempt') == claim['running'] and type(pid) is int
                            and pid > 0 and _is_pid_alive(pid)):
                        return {'route': 'in_progress', 'request_id': request_id,
                                'reason': '本次评分正在处理，请等待结果。'}
            self.store.record_value_dispatch(
                candidate_id, candidate_sha256, request_id, 'started',
            )
            try:
                with self.store.native.read_only() as db:
                    existing = db.execute('SELECT 1 FROM ri_requests WHERE id=?', (request_id,)).fetchone()
                if existing:
                    # R4: Reconcile outbox & orphaned claims before re-executing any missing seat.
                    self.store.reconcile_request(request_id, inbox=self.inbox)
                    request = self.store.get(request_id)
                else:
                    prepared = self.pool.runtime.prepare(
                        ['review', 'review_2'], candidate_id=candidate_id,
                    )
                    if prepared.get('route') != 'run':
                        questions = prepared.get('questions') or []
                        reason = prepared.get('reason') or (questions[0].get('question') if questions else '')
                        if prepared.get('route') == 'blocked' and not reason:
                            reason = prepared.get('reason') or 'Agent 池当前不能派工'
                        self.store.record_value_dispatch(
                            candidate_id, candidate_sha256, request_id, 'blocked', str(reason)[:512],
                        )
                        return {'route': prepared.get('route', 'blocked'), 'request_id': request_id,
                                'reason': str(reason)[:512]}
                    pair = prepared['selections']
                    request = self.store.create(
                        candidate_id, pair['review'], pair['review_2'],
                        '新经验价值评分：两名独立审查节点分别给出 0–10 分、重复经验标识、判断依据，并引用候选材料；核心按 6/4 规则自动结算，不代表用户批准。',
                        [{'ref': item['staged_path'], 'sha256': candidate_sha256}],
                        request_id=request_id,
                        dsh_channel='backend_adapter', peer_channel='backend_adapter',
                        review_type='new_experience', value_review=True,
                    )
                if request.get('state') == 'stale':
                    return {'route': 'blocked', 'request_id': request_id, 'state': 'stale',
                            'reason': '原审查请求已失效，请人工核对材料与初审版本，勿重复派发旧卡。'}
                if request.get('state') == 'binding_unavailable':
                    reason = '暂时无法读取原材料，请核实文件可用性后重试。'
                    self.store.record_value_dispatch(candidate_id, candidate_sha256, request_id, 'blocked', reason)
                    return {'route': 'blocked', 'request_id': request_id, 'reason': reason,
                            'state': 'binding_unavailable'}
                receipts = request['receipts']
                for assignment in request['assignments']:
                    if not assignment['active']:
                        continue
                    latest = next((receipt for receipt in reversed(receipts)
                                   if receipt['assignment_id'] == assignment['id']), None)
                    if latest and latest['status'] == 'valid':
                        continue
                    self.backends.execute(assignment['id'], require_test=True)
                request = self.store.get(request_id)
                self.store.deliver(self.inbox)
                self.store.recover_pending_references()
                pending = next((row for row in self.store.native.value_review_queue()
                                if row['task_id'] == candidate_id and row['candidate_sha256'] == candidate_sha256), None)
                if pending and pending['dispatch'].get('block_code') == 'binding_invalidated':
                    return {'route': 'blocked', 'request_id': request_id, 'reason': pending['dispatch']['reason'],
                            'state': 'stale'}
                if pending and pending['dispatch']['status'] == 'needs_info':
                    return {'route': 'needs_info', 'request_id': request_id, 'reason': pending['dispatch']['reason']}
                if pending:
                    reason = '两份有效价值评分回执尚未齐备；候选仍留在待价值评分队列。'
                    self.store.record_value_dispatch(
                        candidate_id, candidate_sha256, request_id, 'waiting_receipts', reason,
                    )
                    return {'route': 'waiting_receipts', 'request_id': request_id, 'reason': reason,
                            'state': request['state']}
                return {'route': 'completed', 'request_id': request_id, 'state': request['state']}
            except BindingUnavailable as exc:
                self.store.record_value_dispatch(candidate_id, candidate_sha256, request_id, 'blocked', str(exc))
                return {'route': 'blocked', 'request_id': request_id, 'state': 'binding_unavailable',
                        'reason': str(exc)}
            except Exception as exc:
                try:
                    self.store.record_value_dispatch(
                        candidate_id, candidate_sha256, request_id, 'failed', str(exc)[:512],
                    )
                except ValueError:
                    pass
                return {'route': 'failed', 'request_id': request_id, 'reason': str(exc)[:512]}

        with value_dispatch_guard(self.store.native, request_id) as admitted:
            if not admitted:
                return 200, {'ok': True, 'result': {'route': 'in_progress', 'request_id': request_id,
                                                   'reason': '本次评分正在处理，请等待结果。'}}
            return self.perform(action)

    def receive(self, req):
        return self.perform(lambda: self.store.receive(req.json()))

    def manual_prepare(self, req):
        data = req.json()
        return self.perform(lambda: self.store.manual_prepare(data['assignment_id'], data.get('mode')))

    def manual_sent(self, req):
        return self.perform(lambda: self.store.manual_mark_sent(req.json()['assignment_id']))

    def manual_check(self, req):
        return self.perform(lambda: self.store.manual_check(req.json()['assignment_id']))

    def manual_paste(self, req):
        data = req.json()
        return self.perform(lambda: self.store.manual_paste(data['assignment_id'], data.get('text', '')))

    def attest(self, req):
        return self.perform(lambda: self.store.attest(**req.json()))

    def replace(self, req):
        data = dict(req.json())
        assignment_id = data.pop('assignment_id', None)
        old_source_id = data.pop('old_source_id', None)
        role = data.pop('role', None)
        if assignment_id is None and old_source_id is None:
            role = 'peer' if role is None else role
            if role not in {'dsh', 'peer'}:
                raise ValueError('只能更换有效审查席位')
        return self.perform(lambda: self.store.replace_reviewer(
            role=role, assignment_id=assignment_id, old_source_id=old_source_id, **data))


    def run(self, req):
        # Synchronous HTTP call; native DSH retains its progress/deadline logic.
        # No automatic retry or replacement on authentication/upstream failures.
        return self.perform(lambda: self.backends.execute(req.json()['assignment_id']))

    def retry(self, req):
        req.json()
        return self.perform(lambda: {'state': 'outbox_checked'})

    def validation_resume(self, req):
        def action():
            from xiaoba_agentos.experience_workflow import resume_paused_validation
            with self.store.native.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                return resume_paused_validation(self.store.native, db, req.json()['candidate_id'])
        return self.perform(action)

    def validation_diff(self, req):
        data = req.json()
        return self.perform(lambda: self.store.native.submit_validation_diff_materials(data['candidate_id'], data['materials']))

    def start(self):
        def loop():
            while not self.stopping.wait(2):
                try:
                    self.pool.tmux.collect()
                except Exception:
                    self.ctx.log(self.id, '用户在场回执收取待重试', level='warning')
                try:
                    # Revalidate against the original card before every delivery.
                    self.store.reconcile_for_delivery()
                    self.store.deliver(self.inbox)
                    # 卡 75C-r2：后台空闲循环有界重放待登记（每批至多 50，不含死信）。
                    self.store.recover_pending_references()
                except Exception:
                    self.ctx.log(self.id, '材料归集待重试', level='warning')
        def revisions():
            while not self.stopping.wait(2):
                try: self.prepare_revisions()
                except Exception: self.ctx.log(self.id,'复用改动派审查待重试',level='warning')
        self.revision_thread = threading.Thread(target=revisions, daemon=True)
        self.revision_thread.start()
        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()
        self.backends.close()
        revision_thread=getattr(self,'revision_thread',None)
        if revision_thread: revision_thread.join(timeout=5)
        if self.thread:
            self.thread.join(timeout=5)

    def health(self):
        return {'status': 'ok' if self.inbox.online else 'warn',
                'detail': '裁决材料收件箱在线；经验批准沿用原入口' if self.inbox.online else '收件箱离线，保留待投递材料'}
