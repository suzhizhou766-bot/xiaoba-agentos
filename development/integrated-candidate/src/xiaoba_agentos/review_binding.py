"""Release-only review constraints. Never start a runner or change a node here."""
from contextlib import contextmanager, closing, nullcontext
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import uuid

from .store_common import _canonical
from .task_context import freeze_materials
from . import pool_dispatch as pool


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


@contextmanager
def read_database(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), '验收数据库不可用')
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        yield db


def source_context(db, work_id, host):
    from .task_participants import execution_context
    from .store import EventStore
    require(EventStore.verify_event_chain_tx(db)['ok'], '验收事件链校验失败')
    require(not host or (set(host) == {'id','entry','model'} and
                         all(isinstance(x,str) and x.strip() for x in host.values())), '宿主身份不完整')
    # The prospective task has no events. Resolve the actual source graph,
    # including unsuccessful runs, using the same query as the Worker.
    snapshot = {'review_context': {'work_task_id': work_id, 'host': host}}
    probe = {'id': str(uuid.uuid4()), 'execution_snapshot_json': _canonical(snapshot)}
    return execution_context(None, probe, db=db)


def qualified_nodes(db):
    store = SimpleNamespace(read_only=lambda: nullcontext(db))
    result = []
    for source in pool.load_sources(store):
        tested = ((source.get('node') or {}).get('test') or {}).get('status') == 'passed'
        n = pool.node_view(source, store if tested else None)
        # Keep disabled and collaboration-only identities for conflict checks.
        # node_view already excludes them from ready_review.
        # Synthetic names are supported by unit-test fixtures in node_view.
        # They do not establish a live identity for an actual release.
        if not Path(str(n['entry'] or '')).is_absolute() or n['readiness']['reason'] != 'tested':
            n['ready_review'] = False
        result.append(n)
    return pool.worker_nodes(result)


def check_pair(nodes, ids, excluded, host=None):
    require(len(ids) in (1, 2) and len(set(ids)) == len(ids) and all(ids),
            '审查席位缺失、重复或过多')
    chosen = [n for n in nodes if n['node_id'] in ids]
    require(len(chosen) == len(ids) and all(n['ready_review'] for n in chosen),
            '指定审查节点不存在或未就绪')
    require(not set(ids).intersection(excluded), '审查节点参与了本次工作')
    require(bool(host) == (len(ids) == 1), '一席需独立宿主，两席不能再附宿主')
    # Different entry spellings can still be one executable: re-check the
    # verified program, not only the frozen independence key.
    if len(chosen) == 2:
        require(not pool.program_conflict(chosen[0], chosen[1]), pool.SAME_ENTRY)
    if host:
        available = pool.select_reviewers(nodes, exclude_ids=excluded)
        require(available['route'] != 'run', '已有两名合格池审查员，宿主不能抢占第二席')
        require(host['id'] not in ids and host['id'] not in excluded, '宿主身份重复或参与本次工作')
        require(not chosen or not pool.program_conflict(chosen[0], host),
                '宿主与审查节点是同一入口程序，不能算两份独立审查')
    decision = pool.select_reviewers(chosen, exclude_ids=excluded, host=host)
    require(decision['route'] == 'run' and len(decision['reviewers']) + int(decision['host']) == 2,
            '必须具备两份独立审查资格')
    return {n['node_id']: list(n['independence']) for n in chosen}


def expand_exclusions(nodes, excluded, host):
    excluded = set(excluded)
    used_nodes = [n for n in nodes if n['node_id'] in excluded]
    used = {tuple(n['independence']) for n in used_nodes}
    # An alias of a node that already worked is the same source: drop it from
    # the seat pool by verified program as well as by the recorded key.
    def same_source(node):
        return (tuple(node['independence']) in used
                or any(pool.program_conflict(node, other) for other in used_nodes))
    if host and (tuple(host['independence']) in used
                 or any(pool.program_conflict(host, other) for other in used_nodes)):
        raise ValueError('宿主与已有作者或执行者同源')
    return sorted(excluded | {n['node_id'] for n in nodes if same_source(n)})


def review_seats(db, ids, authors, executors, work_id=None, host=None):
    actual = source_context(db, work_id, host)
    avoid = sorted(set(authors) | set(executors) | set(actual['excluded_ids']))
    nodes = qualified_nodes(db)
    avoid = expand_exclusions(nodes, avoid, actual['host'])
    keys = check_pair(nodes, ids, avoid, actual['host'])
    return dict(pool=keys, host=host, excluded=avoid, work_task_id=work_id,
                authors=sorted(set(authors)), executors=sorted(set(executors)))


def continuation_scope(version, baseline, scope, anchor, source, task):
    return dict(version=version, baseline=baseline, scope_digest=digest(sorted(scope)),
                anchor=anchor, third_source=source, third_task=task)


def continuation_binding(grant, number, source, previous, task, changed, materials):
    return digest(dict(grant=digest(grant), round=number, current=source,
                       previous=previous, task=task, changed=sorted(changed), materials=materials))


def check_continuation(plan):
    number = plan['round']
    if number <= 3:
        require(not plan.get('continuation') and not plan.get('continuation_binding'),
                '自动三轮内不接受预填续审授权')
        return
    grant = plan.get('continuation')
    require(isinstance(grant, dict) and grant.get('decision') == 'continue_same_scope'
            and grant.get('channel') == 'terminal_explicit' and grant.get('confirmed_at'),
            '超过三轮需要明确的本人裁决记录')
    require(type(grant.get('max_round')) is int and 4 <= number <= grant['max_round'],
            '本轮超过本人确认的复审上限，暂停派审')
    required = continuation_scope(plan['version'], plan['baseline'], plan['scope'], plan['anchor'],
                                  grant.get('third_source'), grant.get('third_task'))
    require(all(v and grant.get(k) == v for k,v in required.items()), '续审范围与原授权不一致')
    if number == 4:
        require(grant['third_source'] == plan['previous_source'] and grant['third_task'] == plan['prior_task'],
                '续审没有绑定第三轮原任务')
    require(plan.get('continuation_binding') == continuation_binding(
        grant, number, plan['source'], plan['previous_source'], plan['prior_task'],
        plan['changed'], plan['materials']), '续审授权未绑定本轮材料')


def verify_snapshot(plan, snapshot, prompt):
    require(snapshot.get('source_manifest_sha256') == plan['source'] and
            snapshot.get('release_expected_version','').lstrip('v') == plan['version'] and
            snapshot.get('prompt') == prompt and digest(prompt) == plan['prompt_digest'],
            '预检后版本、题面或源码发生变化')
    rc = snapshot['review_context']
    require(rc.get('release_acceptance') is True and rc.get('host') == plan['host'] and
            rc.get('work_task_id') == plan['work_task_id'] and
            bool(rc.get('no_work_task')) != bool(plan['work_task_id']), '预检后参与身份变化')
    require(snapshot.get('material_files', []) == plan['materials'], '预检后审查材料发生变化')
    require(bool(plan['changed']) and set(plan['changed']) <= set(plan['scope']), '复审超出范围')
    require(type(plan['round']) is int and plan['round'] > 0 and (plan['round'] == 1 or
            (plan['prior_task'] and len(plan['materials']) == 2)), '轮次或复审材料不完整')
    check_continuation(plan)


def verify_dispatch(plan, snapshot, task, config):
    verify_snapshot(plan, snapshot, task['prompt'])
    require(config.config_sha256 == plan['config'], '派工前配置变化')
    require(task.get('execution_snapshot_hash') == digest(snapshot), '发版快照摘要不匹配')
    require(plan['source'] == hashlib.sha256((config.project_dir/'SOURCE_MANIFEST.json').read_bytes()).hexdigest(),
            '派工前源码清单变化')
    require(freeze_materials([x['path'] for x in plan['materials']]) == plan['materials'],
            '派工前审查材料变化')


def verify_votes(plan, reviewers, host_id, nodes):
    require(set(reviewers) == set(plan['pool']) and host_id == (plan['host'] or {}).get('id'),
            '实际验收席位与预检记录不符')
    live = {n['node_id']: list(n.get('independence') or ()) for n in nodes}
    require(all(live.get(k) == v for k, v in plan['pool'].items()), '验收入口或模型变化')
