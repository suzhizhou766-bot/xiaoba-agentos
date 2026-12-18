"""Stable, content-free diagnostics and cooldown from settled pool events."""
import json
import re
import time

WINDOW = 15 * 60
COOLDOWN = 30 * 60
LIMIT = 3
TRANSIENT = frozenset(('external_rate_limited', 'external_idle_timeout', 'external_disconnect'))
RECEIPT_REPORTED_BLOCKED = 'receipt_reported_blocked'
RECEIPT_REPORTED_FAILED = 'receipt_reported_failed'
# Exact WorkspaceError codes from ingress staging/manifest preparation.
# Unknown exceptions or matching prose are not material-gate evidence.
MATERIAL_FAILURE_LABELS = {
    'missing_materials': '缺少合规的材料声明；请核对任务卡、补齐依据并重新提交',
    'material_missing': '声明的材料未找到或不可读取；请核对原路径，更换材料须重新声明并提交',
    'material_hash_mismatch': '材料与冻结摘要不符；请核对原件，变更材料须重新声明并提交',
    'material_symlink': '材料或副本路径未通过符号链接校验；请核对实际文件，再声明并提交',
    'material_sensitive': '材料未通过敏感资料检查；请改用不含凭据的授权材料，重新声明并提交',
    'material_limit': '材料超过派工上限；请缩小材料范围或拆分任务后重新提交',
}
WORKER_SEAT_STALE = 'worker_seat_stale'
TASK_SCOPE_FAILURES = frozenset(MATERIAL_FAILURE_LABELS) | {RECEIPT_REPORTED_BLOCKED, WORKER_SEAT_STALE}
LABELS = {
    WORKER_SEAT_STALE: '席位或任务材料已变更，未继续派发；请核对当前席位，变更冻结材料须重新提交',
    **MATERIAL_FAILURE_LABELS,
    'external_auth_failed': '登录或认证失效，请本人核实后重新测活',
    'external_output_budget_exhausted': '本轮输出预算耗尽，请拆分任务',
    'external_cli_failed': '调用异常退出，请检查节点',
    'external_idle_timeout': '无进展超时',
    'external_rate_limited': '暂时限流或服务繁忙',
    'external_quota_exhausted': '额度耗尽，停止重发',
    'external_disconnect': '上游连接中断',
    'external_offline': '节点不可用，请本人检查入口',
    'external_upstream': '外部服务失败，重试安全性未确认',
    'receipt_policy_rejected': '回执未通过内容检查 B19',
    'receipt_format_invalid': '回执缺失或格式不合格',
    RECEIPT_REPORTED_BLOCKED: '节点通过工作回执报告任务受阻；请核对本次任务材料、权限或范围，再决定下一步',
    RECEIPT_REPORTED_FAILED: '节点通过工作回执报告本步未完成；请查看当日工作回执，再决定是否恢复或重交任务',
    'receipt_log_integrity': '工作日志归属、历史或派工卡核验失败，请保留现场',
    'permission_denied': '执行权限不足，请核对任务范围',
    'internal_unknown_candidate': '未分类故障，需人工检查',
}
BY_CODE = {
    **{code: code for code in MATERIAL_FAILURE_LABELS},
    'cli_not_logged_in':'external_auth_failed', 'cli_output_limit':'external_output_budget_exhausted',
    'cli_no_progress':'external_idle_timeout', 'cli_timeout':'external_idle_timeout',
    'worklog_non_answer':'receipt_policy_rejected', 'permission_denied':'permission_denied',
    'entry_unavailable':'external_offline', 'unsupported_entry':'external_offline',
    'model_not_recognized':'external_offline', 'call_terminated':'external_offline',
    **{key:'receipt_log_integrity' for key in ('worklog_owner_mismatch','worklog_history_changed',
        'worklog_card_changed','worklog_busy')},
    **{key:'receipt_format_invalid' for key in ('worklog_task_mismatch','worklog_receipt_invalid',
        'worklog_path_invalid','worklog_limit','worklog_receipt_conflict','receipt_missing')},
}
STOP = frozenset(LABELS) - TRANSIENT - {'external_upstream','external_cli_failed'}
_STATUS = re.compile(r'(?i)(?:\b(?:http(?:/\d(?:\.\d)?)?|status|error|code)\b|状态码)\W{0,3}(?:code\W{0,3})?(401|403|429|500|503)\b')


def diagnostic_code(text):
    """Only inspect diagnostic channels. Never persist the text or infer a budget from prose."""
    text = str(text).lower()
    status = set(_STATUS.findall(text))
    if status & {'401','403'} or any(s in text for s in ('not logged in','invalid api key','unauthorized',
           '403 forbidden','authentication failed','authorization failed','未登录','登录失效','please sign in')):
        return 'external_auth_failed'
    if any(s in text for s in ('insufficient_quota','quota exhausted','quota exceeded','exceeded your current quota',
                               'out of credits','billing limit','billing hard limit','balance exhausted','payment required','额度耗尽','余额不足')):
        return 'external_quota_exhausted'
    if 'connection refused' in text or 'econnrefused' in text:
        return 'external_offline'
    # A 500 can already include several native client retries. Keep the
    # upstream diagnosis without granting an extra retry to the worker.
    if '500' in status or re.search(r'\bserver:\s*500\b', text):
        return 'external_upstream'
    if status & {'429','503'} or any(s in text for s in ('too many requests','service unavailable','rate limit')):
        return 'external_rate_limited'
    if any(s in text for s in ('connection reset','econnreset','unexpected eof','connection aborted','broken pipe')):
        return 'external_disconnect'
    if 'timed out' in text or 'timeout' in text:
        return 'external_idle_timeout'
    return ''


def classify_pool(exc):
    code = getattr(exc, 'code', '')
    if not isinstance(code,str):
        code = ''
    declared = tuple('external_auth_failed' if tag == 'external_auth' else tag
                     for tag in (getattr(exc,'pool_failure_code', ''),getattr(exc,'failure_class', ''))
                     if isinstance(tag,str))
    if getattr(exc,'output_limit_exhausted',False) is True:
        return 'external_output_budget_exhausted'
    hints = (*declared, BY_CODE.get(code,''), diagnostic_code(exc))
    # A timeout is a symptom. Explicit hard stops override every retry path.
    for tag in hints:
        if tag in STOP:
            return tag
    for tag in hints:
        if tag in LABELS:
            return tag
    if isinstance(exc, TimeoutError):
        return 'external_idle_timeout'
    if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
        return 'external_disconnect'
    if code == 'cli_failed':
        return 'external_cli_failed'
    return 'internal_unknown_candidate'


def stale_worker_seat():
    from .adapters import PermanentAdapterError
    fault = PermanentAdapterError(LABELS[WORKER_SEAT_STALE])
    fault.pool_failure_code = fault.failure_class = WORKER_SEAT_STALE
    return fault


def adapter_fault(exc, *, safe_review=False):
    from .adapters import PermanentAdapterError, TransientAdapterError
    code = classify_pool(exc)
    retry = safe_review is True and code in TRANSIENT
    details = []
    for attr,label in (('exit_code','退出码'), ('idle_seconds','等待秒数'), ('last_progress_at','最后进展时间')):
        value = getattr(exc,attr,None)
        if type(value) is int and -255 <= value <= 9999999999:
            details.append(label + '=' + str(value))
    prefix = '任务材料核验未通过：' if code in MATERIAL_FAILURE_LABELS else '节点调用未写出合格回执：'
    message = prefix + LABELS[code] + ' [' + code + '] ' + ' '.join(details)
    fault = (TransientAdapterError if retry else PermanentAdapterError)(message.strip())
    fault.pool_failure_code = fault.failure_class = code
    fault.external_upstream = retry
    if code == 'external_output_budget_exhausted':
        fault.output_limit_exhausted = True
    return fault


def is_task_scope_failure(code: object) -> bool:
    """Only the known structured codes are neutral to node health."""
    return isinstance(code, str) and code in TASK_SCOPE_FAILURES


def recovery_needs_health(failure):
    """Only an unambiguously task-scoped failure is exempt from this gate."""
    return not (isinstance(failure, dict)
                and is_task_scope_failure(failure.get('failure_class'))
                and failure.get('external', False) is False)


def cooldown(db, node_id, now=None):
    """Read the last three consecutive failures since a verified node test or success.

    The window is anchored at the newest failure, not the current time. A cooldown
    therefore survives restart and lasts the full thirty minutes.
    """
    now = time.time() if now is None else now
    # Keep intervening successes and retests even when their clocks ran behind.
    rows = db.execute("""SELECT event_type,created_at,payload_json FROM events
        WHERE event_type IN ('agent.finished','agent_pool.test_finished')
        AND sequence >= (SELECT MIN(sequence) FROM events
            WHERE event_type='agent.finished' AND created_at >= ?)
        ORDER BY sequence DESC""", (now-COOLDOWN-WINDOW,))
    failures = []
    for kind,stamp,raw in rows:
        event = json.loads(raw)
        if kind == 'agent_pool.test_finished':
            if event.get('node_id') == node_id and event.get('test',{}).get('status') == 'passed':
                return None
            continue
        if event.get('agent') != node_id:
            continue
        if event.get('status') == 'completed':
            return None
        code = event.get('pool_failure_code')
        if is_task_scope_failure(code):
            # A task-level block is neither a failing node test nor a new
            # success. Ignore it without clearing genuine failures on either side.
            continue
        if (event.get('status') not in ('permanent_error','transient_error') or
                code not in LABELS or code == 'permission_denied'):
            failures.clear()
            continue
        failures.append((stamp,code))
        if len(failures)==LIMIT:
            last, reason = failures[0]
            # Sequence defines the final failure. A clock correction can put
            # either extreme in the middle of the three-event window.
            stamps = [item[0] for item in failures]
            if max(stamps)-min(stamps) <= WINDOW and now < last + COOLDOWN:
                return dict(ready=False,reason='cooldown',last_failure_at=last,
                            failure_code=reason,failure_label=LABELS[reason],
                            cooldown_until=last+COOLDOWN,failures=LIMIT)
            failures.pop(0)  # an older live trip survives a late in-flight failure
    return None
