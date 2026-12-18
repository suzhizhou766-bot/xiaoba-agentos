"""Plan release reviews without model calls. Round four requires operator confirmation."""
from pathlib import Path
import difflib
import hashlib
import json
import sys
import secrets
from datetime import datetime, timezone

from release_review_orchestrator import build_incremental_review_packet
from xiaoba_agentos.review_binding import (
    digest, require, read_database, review_seats, verify_snapshot,
    continuation_scope, continuation_binding, check_continuation,
)
from xiaoba_agentos.task_context import freeze_materials
from xiaoba_agentos.store import EventStore

MANIFEST = 'SOURCE_MANIFEST.json'


class DecisionRequired(ValueError):
    """The automatic review window is closed. No task may be submitted."""


def source(root, expected):
    manifest = root / MANIFEST
    require(not manifest.is_symlink() and hashlib.sha256(manifest.read_bytes()).hexdigest() == expected,
            '版本清单与绑定摘要不符')
    entries = json.loads(manifest.read_bytes())['files']
    require(isinstance(entries, dict) and entries, '无可用审查清单')
    for name, value in entries.items():
        p = root / name
        require(p.resolve() == p and p.is_relative_to(root) and p.is_file()
                and hashlib.sha256(p.read_bytes()).hexdigest() == value, '版本文件与清单不符')
    return entries


def check_diff(before, after, paths, raw):
    # Regenerate the entire unified diff. Checking headers alone misses a
    # dropped hunk, unrelated material or a stale change with the same name.
    lines = []
    for rel in sorted(set(paths) | {MANIFEST}):
        left, right = before / rel, after / rel
        for path in (left, right):
            require(path.resolve() == path, '差异文件不能通过链接跳转')
        a = left.read_bytes().decode().splitlines(True) if left.exists() else []
        b = right.read_bytes().decode().splitlines(True) if right.exists() else []
        for line in difflib.unified_diff(a, b, fromfile='a/'+rel if left.exists() else '/dev/null',
                                         tofile='b/'+rel if right.exists() else '/dev/null'):
            lines.append(line if line.endswith('\n') else line+'\n\\ No newline at end of file\n')
    require(raw == ''.join(lines).encode(), '复审差异与两轮实际文件不符')


def prior_task(db_path, task_id):
    with read_database(db_path) as db:
        require(EventStore.verify_event_chain_tx(db)['ok'], '上轮事件链不完整')
        row = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
        require(row and row['status'] == 'completed', '上轮未完成，请先核实原任务')
        snap = json.loads(row['execution_snapshot_json'])
        evidence = db.execute("SELECT payload_json FROM events WHERE event_type='task.submitted' AND task_id=?",
                              (task_id,)).fetchall()
        require(len(evidence) == 1 and json.loads(evidence[0][0])['execution_snapshot_hash'] ==
                row['execution_snapshot_hash'] == digest(snap), '上轮快照未绑定提交事件')
        plan = snap['release_review']
        verify_snapshot(plan, snap, row['prompt'])
        done = {r[0] for r in db.execute(
            "SELECT agent_name FROM agent_runs WHERE task_id=? AND status='completed' AND length(trim(output))>0",
            (task_id,))}
        require(set(plan['pool']) == done, '上轮缺少实际审查记录')
        if plan['host']:
            require(db.execute("SELECT 1 FROM events WHERE task_id=? AND event_type='host.receipt_accepted'",
                               (task_id,)).fetchone(), '上轮缺少宿主结算记录')
        return plan


def confirm_on_terminal(context, scope, changed):
    """An explicit operator action, not authentication of the person at the keyboard."""
    require(sys.stdin.isatty() and sys.stderr.isatty(), '续审确认必须由本人在交互终端完成')
    code = secrets.token_hex(4)
    expected = '继续复审 ' + context['version'] + ' ' + code
    print('已达到三轮上限。仅限本版原范围，继续至收敛或本人指定轮次。'
          '不授权发布，不继承旧票。直接回车停止。', file=sys.stderr)
    print(json.dumps(context, ensure_ascii=False, indent=2), file=sys.stderr)
    for rel in sorted(scope):
        print('本轮变动 ' if rel in changed else '原有范围 ', json.dumps(rel, ensure_ascii=False),
              file=sys.stderr)
    print('本人确认请输入 ' + expected + ' 空格和准许的最后一轮轮次（至少 4）', file=sys.stderr, flush=True)
    phrase, _, limit = sys.stdin.readline().strip().rpartition(' ')
    require(phrase == expected and limit.isascii() and limit.isdecimal() and len(limit)<=6 and int(limit)>=4,
            '未获明确的有限轮次续审确认')
    return dict(context, decision='continue_same_scope', channel='terminal_explicit', max_round=int(limit),
                confirmed_at=datetime.now(timezone.utc).isoformat())


def build_round(number, current, baseline, *, last=None, previous=None, defects=None, continuation=None):
    require(type(number) is int and number > 0, '轮数必须为正整数')
    if number > 3:
        require(isinstance(continuation, dict) and continuation.get('decision') == 'continue_same_scope'
                and continuation.get('channel') == 'terminal_explicit' and continuation.get('confirmed_at')
                and type(continuation.get('max_round')) is int and number <= continuation['max_round'],
                '已到三轮熔断点，需要用户裁决，不自动续审')
    else:
        require(continuation is None, '前三轮不得附带续审确认')
    if number > 1:
        require(last and previous and defects and last['round'] == number-1, '上轮证据缺失或轮次不连续')
    packet = build_incremental_review_packet(
        number, prev_manifest=baseline if number == 1 else previous,
        curr_manifest=current, prev_defects=defects, max_rounds=max(number, 3))
    require(packet['allow_dispatch'], '本轮不能自动派审')
    changed = packet['diff']['changed_files']
    require(bool(changed) and current != baseline, '没有新的变更，不重复派审')
    scope = changed if number == 1 else last['scope']
    require(set(changed) <= set(scope), '本轮变更超出首轮范围，需要用户裁决')
    # All first-round changes include deletions. The helper also has a
    # full-repository view, which must not erase deleted paths.
    return dict(round=number, mode=packet['mode'], changed=changed, scope=scope,
                instruction=packet['scope_instruction'], defects=packet['defect_checklist'])


def prepare(pf, args, report):
    from xiaoba_agentos.config import AppConfig
    from xiaoba_agentos.release import release_binding_status
    cfg = AppConfig.load(Path(args.config))
    binding = release_binding_status(cfg)
    manifest = report['checks']['source_manifest']['sha256']
    require(binding.get('ok') and binding.get('acceptance_mode')
            and binding.get('runtime_source_manifest_sha256') == manifest,
            '验收执行环境没有绑定本次隔离稿')
    require(bool(args.work_task) != args.no_work_task, '必须明确有无来源工作任务')
    require(not args.context_file, '审查材料请通过 --material 传入')
    require(pf.get('ledger') and report['checks']['deferred_items'].get('checked'),
            '缺少延期台账或对账结果')
    version = pf['expected_version'].removeprefix('v')
    ledger = json.loads(Path(pf['ledger']).read_bytes())
    if isinstance(ledger, dict) and ledger.get('release_target'):
        require(ledger['release_target'].removeprefix('v') == version, '延期台账版本不符')
    require(cfg.expected_release_version.removeprefix('v') == version, '配置版本与预检不符')
    number = int(pf['round'])
    confirm = pf.get('confirm_continuation', False)
    require(not confirm or (number == 4 and not pf.get('preflight_only')),
            '仅限第四轮本人交互确认，只读预检不能授权')
    host = dict(id=args.host_id, entry=args.host_entry, model=args.host_model) if any(
        (args.host_id, args.host_entry, args.host_model)) else None
    with read_database(cfg.database_path) as db:
        seats = review_seats(db, pf['reviewer'], pf['author'], pf['executor'], args.work_task, host)
    prior = pf.get('previous_task')
    first = Path(pf['project_root']).resolve()/'.runtime/releases'
    index = json.loads((first/'index.json').read_bytes())
    record, = [x for x in index['releases'] if x['version'] == index['current_release']]
    old = first/record['path']/'agentos'
    require(old.is_relative_to(first) and old.resolve() == old, '前驱路径不符')
    baseline = source(old, pf['predecessor_sha256'])
    current = source(cfg.project_dir, manifest)
    materials = freeze_materials(args.material)
    last = previous = defects = continuation = None
    if number == 1:
        require(not any((prior, pf.get('previous_db'), pf.get('previous_root'))), '首轮不能带上轮参数')
    else:
        require(prior and pf.get('previous_db') and pf.get('previous_root'), '缺少上轮任务、验收库或源码根')
        last = prior_task(pf['previous_db'], prior)
        require(last['version'] == version and last['baseline'] == pf['predecessor_sha256'],
                '不能跨版本或前驱复用历史审查')
        require(set(last['excluded']) <= set(seats['excluded']), '上轮参与者不能从回避名单消失')
        require(last['round'] == number-1, '上轮记录不连续')
        before = Path(pf['previous_root']).resolve()
        previous = source(before, last['source'])
        require(len(materials) == 2, '复审只提交差异和问题逐条复核表')
        first_file, second_file = (Path(m['path']) for m in materials)
        require(first_file.is_file() and second_file.is_file() and first_file != second_file,
                '复审须交两份独立文件')
        checklist = second_file.read_text().strip()
        require(checklist and not any(x.startswith(('--- a/', 'diff --git ', '@@ -')) for x in checklist.splitlines()),
                '缺少上轮问题复核表或混入额外差异')
        defects = [dict(id='prior-checklist', summary='逐条核验上轮问题', file=second_file.name)]
        delta = sorted(k for k in set(previous)|set(current) if previous.get(k) != current.get(k))
        require(delta and set(delta) <= set(last['scope']), '没有增量或超出原范围，暂停复审')
        check_diff(before, cfg.project_dir, delta, first_file.read_bytes())
        require(materials == freeze_materials(args.material), '复核时材料发生变化')
        if number == 4:
            if not confirm:
                raise DecisionRequired('三轮未收敛，暂停自动派审并交用户裁决')
            context = continuation_scope(version, pf['predecessor_sha256'], last['scope'],
                                         last['anchor'], last['source'], prior)
            continuation = confirm_on_terminal(context, last['scope'], delta)
        elif number > 4:
            continuation = last['continuation']
            if number > continuation['max_round']:
                raise DecisionRequired('已用完本人许可的轮次，暂停派审')
    plan = build_round(number, current, baseline, last=last, previous=previous,
                       defects=defects, continuation=continuation)
    summary = (f"发布独立审查 · 第 {number} 轮\n" + plan['instruction'] +
               "\n本轮需审路径（含删除项）\n" + "\n".join(plan['changed']) +
               "\n必须独立给出本轮结论，不得沿用往轮通过票。\n")
    if number > 1:
        require(not any(x.startswith(('--- a/', 'diff --git ', '@@ -')) for x in args.prompt.splitlines()),
                '复审题面不能夹带额外差异')
        summary += '只看两份附件。非阻断新问题记录给下一版。\n'
    prompt = summary + '\n' + args.prompt
    plan.update(seats, source=manifest, baseline=pf['predecessor_sha256'], version=version,
                prior_task=prior, previous_source=last['source'] if last else None,
                prompt_digest=digest(prompt), materials=materials, config=cfg.config_sha256,
                ledger_digest=hashlib.sha256(Path(pf['ledger']).read_bytes()).hexdigest())
    plan['anchor'] = last['anchor'] if last else manifest
    if continuation:
        plan['continuation'] = continuation
        plan['continuation_binding'] = continuation_binding(
            continuation, number, manifest, last['source'], prior, plan['changed'], materials)
    check_continuation(plan)
    return plan, prompt
