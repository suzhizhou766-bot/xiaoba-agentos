"""AGY's per-step command and error dialect; lifecycle is shared."""
import json
from xiaoba_agentos.adapters import _agy_result_payload, _is_transient_cli_error, _redact_error
from .resource_agy import InteractiveError, NativeWorkspaceConsent
from .resource_cli import CliWorklogResource

TRUST_PROMPT = 'Do you trust the contents of this project'
MODEL_REJECTED = ('invalid model selection', 'not recognized')
PRE_PROMPT_EOF_MARKERS = ('eligibility check failed', 'loadcodeassist', 'eof')


class AgyCliResource(CliWorklogResource):
    def _command(self, entry, timeout):
        # 卡 43：测试调用传来的期限已经按节点掉线时限算好（上限 300 秒，没设仍 90 秒）；
        # 工作调用不传期限，AGY 自己不限单步打印时间。
        seconds = timeout if timeout else 0
        return [entry, '--input-format', 'stream-json', '--output-format', 'stream-json',
                *(['--model', self.model] if self.model else []), '--mode', 'accept-edits', '--sandbox',
                '--print-timeout', '%ds' % seconds]

    def _input(self, ticket, health_only):
        message = {'event': 'user', 'message': {'content': self._dispatch(ticket, health_only)}}
        return (json.dumps(message, ensure_ascii=False) + '\n').encode()

    def _result_status(self):
        try:
            payload = _agy_result_payload(bytes(self._stdout).decode('utf-8', 'replace'))
        except Exception: return None
        return str(payload.get('status', '')).upper() or None

    @staticmethod
    def _model_rejected(*texts):
        """Whether agy itself said the configured model name is unknown.

        Each text is scanned whole and on its own. The redacted tail keeps only
        the last 2000 characters, and a long `Available models:` list pushes the
        error line out of it, so detection cannot run on that tail.
        """
        return any(all(marker in text.casefold() for marker in MODEL_REJECTED)
                   for text in texts if text)

    @staticmethod
    def _pre_prompt_eof(*texts):
        """Detect pre-prompt loadCodeAssist EOF on a single diagnostic line."""
        for text in texts:
            if not text:
                continue
            for line in text.splitlines():
                low = line.casefold()
                if all(marker in low for marker in PRE_PROMPT_EOF_MARKERS):
                    return True
        return False

    def _settle_exit(self):
        self._drain()
        self._stderr_thread.join(timeout=1)
        process = self._process
        returncode = process.returncode if process is not None else None
        stdout = bytes(self._stdout).decode('utf-8', 'replace')
        stderr = self._stderr_text()
        from .cli_identity import specific_failure
        # 被 SIGTERM/SIGKILL 结束的进程单独归类，绝不显示成“被系统拒绝执行”。
        terminated = specific_failure('agy', 'AGY', self.model, stdout, stderr,
            check_model=False, returncode=returncode)
        if terminated is not None and terminated.code == 'call_terminated':
            raise terminated
        if TRUST_PROMPT in stdout or TRUST_PROMPT in stderr:
            raise NativeWorkspaceConsent()
        if self._model_rejected(stderr, stdout):
            # The name comes from the node configuration only; agy's own output,
            # including its model list, is never parsed, returned or stored.
            failure = InteractiveError('model_not_recognized',
                'AGY不认节点里的模型名“%s”；请在节点设置里点“修改节点”，改成 agy models 列出的名字后重新测试运行。'
                '不自动重试、不换模型、不换后台。' % self.model)
            failure.failure_class = 'permanent'
            raise failure
        # permission_denied（权限系统拒绝读文件/跑命令）优先于 receipt_missing。
        specific = specific_failure('agy', 'AGY', self.model, stdout, stderr,
            check_model=False, returncode=returncode)
        if specific: raise specific
        if returncode == 0 and self._result_status() == 'SUCCESS':
            raise InteractiveError('receipt_missing',
                'AGY本轮已结束，但没有写出合格的任务卡回执；不自动重试。')
        from .cli_identity import diagnostic_text
        if self._pre_prompt_eof(stderr, diagnostic_text(stdout, '')):
            failure = InteractiveError('pre_prompt_eof',
                'AGY 在发送任务前做资格预检时上游连接断开（loadCodeAssist: EOF），'
                '常见于本机代理网络抖动（如 127.0.0.1:7890）；本次尚未开始推理，已保留节点健康资格，请稍后重试。'
                '不自动重试、不换模型、不换后台。')
            failure.failure_class = 'transient'
            failure.pool_failure_code = 'external_disconnect'
            failure.preserve_node_health = True
            failure.exit_code = returncode
            tail = _redact_error(stderr or diagnostic_text(stdout, ''))
            if tail.strip():
                failure.error_tail = tail
            raise failure
        # W1-Bug-3: 保留退出码与脱敏短诊断类，原始输出绝不返出或落盘。
        detail = _redact_error(stderr or stdout or 'agy cli failed')
        failure = InteractiveError('cli_failed',
            'AGY调用未完成本次任务；不自动重试、不换模型、不换后台。')
        failure.failure_class = 'transient' if _is_transient_cli_error(detail) else 'permanent'
        from xiaoba_agentos.pool_faults import diagnostic_code
        failure.pool_failure_code = diagnostic_code(diagnostic_text(stdout, stderr))
        failure.exit_code = returncode
        raise failure

