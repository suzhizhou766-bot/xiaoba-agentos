"""One CLI process per card, with shared workspace, worklog and process ownership.

Raw stdout/stderr only supplies bounded diagnostic classification and event
counts. A validated task-card file receipt is the only business result.
"""
import codecs
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .agent_workspace import AgentWorkspace, WorkspaceError
from .resource_agy import (
    InteractiveError, NativeWorkspaceConsent, ReviewReceiptError,
    REVIEW_RUN_INSTRUCTION, parse_review_receipt
)
from .terminal_preview import TerminalPreview
from .workday import (
    MATERIAL_BYTE_LIMIT, MATERIAL_FILE_LIMIT, WorkdayReceipts, declared_materials,
    material_inventory, staged_evidence_map, strip_ref_anchor,
)


ANTI_DRIFT = '只执行这张卡；不要检索旧任务记录、其它日期的工作日志或小八源码。'
HEALTH_DISPATCH = ('这是文件写回探针，请读取这张卡并直接写入它指定的回执文件。'
    '不要自行做系统健康诊断，不要新建当日台账。')
WORK_DISPATCH = '读取并执行这张任务卡，在卡内指定的当日Markdown工作文件中追加过程和完整回执。'
STDERR_LIMIT = 64 * 1024
PREVIEW_LINES = 40
PREVIEW_BYTES = 64 * 1024
# 凭据文件的文件名特征：只认真正存放凭据的文件，名字里带 login 的源码不算。
MATERIAL_SENSITIVE_NAME = re.compile(
    r'(?i)^(?:\.env(?:\..+)?|\.netrc|\.npmrc|\.pgpass|id_(?:rsa|dsa|ecdsa|ed25519)|'
    r'credentials?(?:\.(?:json|ya?ml|toml|txt|ini))?|secrets?\.(?:json|ya?ml|toml|txt|ini)|'
    r'auth\.json|cookies?(?:\.(?:json|txt|sqlite))?)$'
    r'|\.(?:pem|key|p12|pfx|kdbx)$'
    r'|凭据|密码|密钥|口令')
# 源码和差异检查高置信凭据形态；文档和配置保留原有的额外检查。
MATERIAL_CODE_SUFFIXES = frozenset(('.py', '.pyi', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx',
    '.html', '.css', '.sh', '.zsh', '.bash', '.swift', '.c', '.h', '.go', '.rs', '.java',
    '.diff', '.patch'))
MATERIAL_PRIVATE_KEY = re.compile(r'-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----\s*[A-Za-z0-9+/=]{16,}')
MATERIAL_DIFF_SUFFIXES = frozenset(('.diff', '.patch'))
# Unified diffs may carry the original data as well as the new data.
MATERIAL_DIFF_PRIVATE_KEY = re.compile(
    r'(?m)^[ +\-][ \t]*-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----[ \t]*\r?\n'
    r'[ +\-][ \t]*[A-Za-z0-9+/=]{16,}')
MATERIAL_READ_CHUNK = 64 * 1024


class CliWorklogResource:
    """Shared per-step execution; subclasses only supply the CLI dialect."""

    supports_resource_plan = True
    persistent_resource = True
    supports_workday_receipts = True
    execution_mode = 'native_cli_per_step'
    test_budget_seconds = 120
    # Production defaults.  Tests may lower them on an instance; the shipped
    # values stay 300 s of no progress and a 30 s receipt grace window.
    no_progress_seconds = 300
    receipt_grace_seconds = 30
    # 只防失控刷屏。流式输出会带上读过的文件内容，审查大材料时远超 1 MiB；业务结果只看文件回执。
    output_limit = 64 * 1024 * 1024
    # 材料上限取模块常量；测试可在实例上调低，出厂值不变。
    material_file_limit = MATERIAL_FILE_LIMIT
    material_byte_limit = MATERIAL_BYTE_LIMIT

    def __init__(self, source, workspace_root=None):
        self.review_source = json.loads(json.dumps(source))
        self.kind, self.source_ref = source['kind'], source['source_ref']
        self.entry, self.model = source['node']['entry'], source['node']['model']
        self.reasoning_effort = source['node'].get('reasoning_effort')
        limit = source['node'].get('no_progress_seconds', self.no_progress_seconds)
        if type(limit) is int and limit >= 1:
            self.no_progress_seconds = limit
        # 卡 43：测试运行期限跟节点掉线时限走（上限 300 秒），没设掉线时限仍是 90 秒。
        from .cli_identity import test_timeout_seconds
        self._test_timeout_seconds = test_timeout_seconds(source['node'])
        self._serial = threading.Lock()
        self._process = None
        self._workspace_lock = None
        self.workspace = AgentWorkspace(workspace_root, source)
        self.workday = WorkdayReceipts(self.workspace)
        self._preview = TerminalPreview()
        self._state = 'not_started'
        self._retired = False
        self._turns = 0
        self._call_id = None
        self._queue = None
        self._stdout = bytearray()
        self._partial = b''
        self._events = 0
        self._stderr = None
        self._stderr_kept = 0
        self._eof = False
        # Never implement confirm_workspace: a native trust prompt blocks.
        self.pending_action = None

    # -- identity and read-only projection -----------------------------------

    agent_type = 'agy'
    label = 'AGY'
    provider = 'antigravity_cli'

    def resource_identity(self):
        from .cli_identity import cli_identity
        return cli_identity(self.entry, self.workspace, self.agent_type)

    def terminal_snapshot(self):
        return {**self._preview.snapshot(), 'supported': True, 'state': self._state,
                'session_id': self._call_id, 'turn': self._turns}

    # -- lifecycle -----------------------------------------------------------

    def retire(self):
        # Keep an already running receipt, per AgentPool's existing contract.
        self._retired = True
        if self._serial.acquire(blocking=False):
            try: self.close()
            finally: self._serial.release()

    def close(self):
        self._release()
        self._state = 'closed'

    def _release(self):
        """End this call's process group and release the workspace lock."""
        process = self._process
        try: self._kill_group()
        except PermissionError:
            self._retired = True
            raise InteractiveError('session_cleanup_blocked',
                f'系统拒绝结束本次{self.label}进程，请人工核对；本节点停止派活，未绕过系统限制。') from None
        finally:
            self._process = None
            for stream in (getattr(process, 'stdin', None), getattr(process, 'stdout', None), getattr(process, 'stderr', None)):
                try:
                    if stream is not None: stream.close()
                except OSError: pass
            if self._stderr is not None:
                try: self._stderr.close()
                except OSError: pass
                self._stderr = None
            if self._workspace_lock is not None:
                self._workspace_lock.close()
                self._workspace_lock = None

    # -- one CLI invocation --------------------------------------------------

    def _environment(self):
        from .cli_identity import cli_environment
        return cli_environment(self.entry, self.agent_type)

    def _command(self, entry, timeout):
        raise NotImplementedError

    def _input(self, ticket, health_only):
        return (self._dispatch(ticket, health_only) + '\n').encode()

    def _dispatch(self, ticket, health_only):
        # The task itself stays in the card file; argv carries no task text.
        return ((HEALTH_DISPATCH if health_only else WORK_DISPATCH) + ANTI_DRIFT +
                '只执行卡内授权范围；保留先前记录；不用在终端复述结果。\n' +
                'XIAOBA_TASK_CARD=' + json.dumps(str(ticket['card']), ensure_ascii=False))

    def _start(self, directory, ticket, timeout, health_only):
        self.resource_identity()
        argv = self._command(self.entry, timeout)
        self._spawn(argv, directory, self._input(ticket, health_only))
        self._refresh_preview(ticket, self._log_size(ticket))

    def _spawn(self, argv, directory, input_data=None):
        """Own a fresh process group; service dialects send their input over IPC."""
        self._preview = TerminalPreview()
        self._stdout = bytearray()
        self._partial = b''
        self._events = 0
        self._eof = False
        self._stderr = tempfile.TemporaryFile()
        self._stderr_kept = 0
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=str(directory), env=self._environment(),
            start_new_session=True, close_fds=True)
        self._process = process
        try:
            if input_data is not None:
                process.stdin.write(input_data)
                process.stdin.flush()
        finally:
            try: process.stdin.close()
            except OSError: pass
        self._queue = queue.Queue()
        threading.Thread(target=self._pump, args=(process.stdout, self._queue.put),
                         daemon=True).start()
        self._stderr_thread = threading.Thread(target=self._pump_stderr, args=(process.stderr,), daemon=True)
        self._stderr_thread.start()

    def _check_operation(self):
        """Service dialects can finish a request before their server exits."""

    @staticmethod
    def _pump(stream, sink):
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk: break
                sink(chunk)
        except (OSError, ValueError): pass
        finally: sink(None)

    def _pump_stderr(self, stream):
        # Bounded temp file: the raw text is scanned once and never returned.
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk: break
                if self._stderr_kept >= STDERR_LIMIT: continue
                data = chunk[:STDERR_LIMIT - self._stderr_kept]
                self._stderr_kept += len(data)
                self._stderr.write(data)
        except (OSError, ValueError): pass

    def _stderr_text(self):
        if self._stderr is None: return ''
        try:
            self._stderr.flush()
            self._stderr.seek(0)
            return self._stderr.read(STDERR_LIMIT).decode('utf-8', errors='replace')
        except (OSError, ValueError): return ''

    def _log_size(self, ticket):
        try: return ticket['log'].stat().st_size
        except OSError: return 0

    def _refresh_preview(self, ticket, size):
        lines = []
        try:
            with ticket['log'].open('rb') as stream:
                start = max(ticket['prefix_size'], size - PREVIEW_BYTES)
                stream.seek(start)
                lines = stream.read(PREVIEW_BYTES).decode('utf-8', errors='replace').splitlines()
        except (OSError, ValueError): lines = []
        head = '第%d次调用 · 已收到%d条流事件 · 回执%d字节' % (self._turns + 1, self._events, size)
        self._preview.set_screen('\n'.join([head, *lines[-PREVIEW_LINES:]]))

    def _consume(self, chunk):
        """Count complete, parseable JSON lines as verifiable progress."""
        self._partial += chunk
        found = 0
        while b'\n' in self._partial:
            line, self._partial = self._partial.split(b'\n', 1)
            if not line.strip(): continue
            try:
                if isinstance(json.loads(line.decode('utf-8', 'replace')), dict): found += 1
            except (ValueError, UnicodeError): continue
        return found

    def _drain(self):
        """Pick up whatever the child already wrote before we settle."""
        while True:
            try: chunk = self._queue.get_nowait()
            except queue.Empty: return
            if chunk is None: self._eof = True; return
            self._events += self._consume(chunk)

    def _wait(self, ticket, timeout):
        process = self._process
        deadline = None if timeout is None else time.monotonic() + timeout
        last_progress = time.monotonic()
        size = self._log_size(ticket)
        received = 0
        exited_at = None
        while True:
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                self._kill_group()
                raise InteractiveError('cli_timeout', f'{self.label}调用未在本次测试期限内完成；不会自动重测。')
            if now - last_progress >= self.no_progress_seconds:
                self._kill_group()
                failure = InteractiveError('cli_no_progress',
                    f'{self.label}调用连续%d秒无可验证结果进展，已停止本次调用。' % self.no_progress_seconds)
                failure.idle_seconds = int(self.no_progress_seconds)
                failure.last_progress_at = int(time.time() - (now - last_progress))
                raise failure
            try: chunk = self._queue.get(timeout=0.05)
            except queue.Empty: chunk = b''
            if chunk is None: self._eof = True
            elif chunk:
                received += len(chunk)
                if received > self.output_limit:
                    self._kill_group()
                    raise InteractiveError('cli_output_limit',
                        f'{self.label}输出超过安全上限，已停止；不保存原始输出。')
                self._stdout.extend(chunk)
                found = self._consume(chunk)
                if found:
                    self._events += found
            # stdout never supplies a business result; only the file does.
            try:
                receipt = self.workday.read(ticket)
            except WorkspaceError as error:
                # 进程还在跑时，写坏的回执块不算结论，节点可能还在写；退出时仍判无效。
                if error.code != 'worklog_receipt_invalid' or process.poll() is not None: raise
                receipt = None
            if receipt is not None:
                self._drain()
                _, terminated = self._settle(receipt, process)
                # 进程可能在 done 行之后又改回执：等它结束再读，证据绑定最终内容。
                receipt = self.workday.read(ticket)
                self._refresh_preview(ticket, self._log_size(ticket))
                if receipt is None:
                    raise WorkspaceError('worklog_receipt_invalid', '节点写完回执后又把它改坏了；原文件保留。')
                return receipt, terminated
            current = self._log_size(ticket)
            if current != size:
                size = current; last_progress = time.monotonic()
                self._refresh_preview(ticket, current)
            self._check_operation()
            if process.poll() is not None:
                # A helper agy left behind may hold stdout open; once the leader
                # has exited, wait at most 2 s for the stream to close.
                exited_at = exited_at or time.monotonic()
                if self._eof or time.monotonic() - exited_at >= 2: break
        # The last write may land between the read above and the exit check.
        receipt = self.workday.read(ticket)
        if receipt is not None:
            self._drain()
            self._refresh_preview(ticket, self._log_size(ticket))
            return receipt, False
        return self._settle_exit()

    def _settle(self, receipt, process):
        if process.poll() is not None: return receipt, False
        grace = time.monotonic() + self.receipt_grace_seconds
        while time.monotonic() < grace:
            if process.poll() is not None: return receipt, False
            time.sleep(0.02)
        self._kill_group()
        return receipt, True

    def _settle_exit(self):
        self._drain()
        self._stderr_thread.join(timeout=1)
        returncode = self._process.returncode if self._process is not None else None
        stdout, stderr = bytes(self._stdout).decode('utf-8', 'replace'), self._stderr_text()
        from .cli_identity import cli_failure
        raise cli_failure(self.agent_type, self.label, self.model, returncode, stdout, stderr)

    def _kill_group(self):
        """End the call's whole process group, including helpers agy left behind.

        Each step starts a fresh group, so an exited agy leader does not mean the
        step is over: anything still in the group would otherwise pile up step
        after step.  SIGTERM first, SIGKILL for whatever remains after 2 s.
        """
        process = self._process
        if process is None: return
        # macOS answers a group holding only unreaped zombies with EPERM.  Reap
        # our own leader first; after that EPERM means nothing is left alive,
        # and only a live leader that still refuses is a blocked cleanup.
        def signal_group(number):
            try: os.killpg(process.pid, number)
            except ProcessLookupError: return False
            except PermissionError:
                # A leader caught mid-exit answers EPERM before poll() can see it.
                try: process.wait(timeout=1)
                except subprocess.TimeoutExpired: raise PermissionError from None
                return False
            return True
        process.poll()
        if not signal_group(signal.SIGTERM): return
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try: process.wait(timeout=0.05)
            except subprocess.TimeoutExpired: pass
            if not signal_group(0): return
        signal_group(signal.SIGKILL)
        try: process.wait(timeout=2)
        except subprocess.TimeoutExpired: pass

    # -- evidence and the shared turn shape ----------------------------------

    def _evidence(self, call_id=None):
        return {'provider': self.provider, 'model': self.model,
                'route_source': 'native_cli_per_step', 'model_source': 'node_configuration' if self.model else 'cli_default',
                'call_id': call_id or self._call_id,
                'execution_mode': self.execution_mode}

    def _failure_evidence(self, exc, call_id):
        evidence = self._evidence(call_id)
        failure_class = getattr(exc, 'failure_class', None)
        if failure_class: evidence['failure_class'] = failure_class
        from xiaoba_agentos.pool_faults import classify_pool
        evidence['pool_failure_code'] = classify_pool(exc)
        exit_code = getattr(exc, 'exit_code', None)
        if isinstance(exit_code, int): evidence['exit_code'] = exit_code
        return evidence

    def _error_tail(self):
        """卡 43：失败记录用的脱敏错误尾部；stdout 原文不返回、不落盘。"""
        from .cli_identity import error_tail
        try:
            stdout = bytes(self._stdout).decode('utf-8', 'replace') if self._stdout else ''
            stderr = self._stderr_text() if self._stderr is not None else ''
            return error_tail(stdout, stderr)
        except (OSError, ValueError):
            return ''

    def _keep_failure_tail(self, exc):
        """把脱敏错误尾部挂到失败异常上，供节点测试结果记录（不保存原始输出）。"""
        if getattr(exc, 'error_tail', None): return
        tail = self._error_tail()
        if tail: exc.error_tail = tail

    # -- material staging: every CLI reads copies in its own workspace -------

    declared_materials = staticmethod(declared_materials)

    def _material_refused(self, source, *, byte_limit):
        """Reject credential material; return size and SHA of the inspected bytes."""
        from xiaoba_agentos.memory import MemoryBridge
        from xiaoba_agentos.task_context import SensitiveTaskInputError, validate_task_input

        def changed():
            raise WorkspaceError('material_hash_mismatch', '任务材料在检查时发生变化，请重新声明。')

        if MATERIAL_SENSITIVE_NAME.search(source.name):
            raise WorkspaceError('material_sensitive',
                '任务材料属于凭据类文件，请改用不含凭据的材料；本次不派活。')
        suffix = source.suffix.lower()
        is_code = suffix in MATERIAL_CODE_SUFFIXES
        try:
            with open(source, 'rb', opener=lambda path, flags: os.open(
                    path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise WorkspaceError('missing_materials', '任务材料必须是独立普通文件；请重新声明。')
                size = info.st_size
                if size > byte_limit:
                    raise WorkspaceError('material_limit', '任务材料总量超过字节上限，本次不派活。')
                prefix_size = min(size, MATERIAL_READ_CHUNK)
                prefix = stream.read(prefix_size)
                if len(prefix) != prefix_size:
                    changed()
                # Recognise tagged Unicode before doing the legacy NUL/binary
                # distinction. Opaque non-code files retain the media route.
                if prefix.startswith((codecs.BOM_UTF32_BE, codecs.BOM_UTF32_LE)):
                    encoding = 'utf-32'
                elif prefix.startswith((codecs.BOM_UTF16_BE, codecs.BOM_UTF16_LE)):
                    encoding = 'utf-16'
                elif b'\0' in prefix:
                    if is_code:
                        raise WorkspaceError('missing_materials',
                            '源码或差异材料不是可检查的文本；请提供文本版本。')
                    hasher = hashlib.sha256(prefix)
                    remaining = size - prefix_size
                    while remaining:
                        chunk = stream.read(min(remaining, MATERIAL_READ_CHUNK))
                        if not chunk:
                            changed()
                        hasher.update(chunk)
                        remaining -= len(chunk)
                    if stream.read(1):
                        changed()
                    return size, hasher.hexdigest()
                else:
                    encoding = 'utf-8'
                if size == prefix_size:
                    content = prefix
                    if stream.read(1):
                        changed()
                else:
                    stream.seek(0)
                    content = stream.read(size + 1)
                    if len(content) != size or not content.startswith(prefix):
                        changed()
        except OSError:
            raise WorkspaceError('material_missing', '已声明材料不可读取；请重新声明。') from None

        text = content.decode(encoding, 'replace')
        if is_code and '\0' in text:
            raise WorkspaceError('missing_materials', '源码或差异材料不是可检查的文本；请提供文本版本。')
        if is_code:
            found = MATERIAL_PRIVATE_KEY.search(text) or (
                suffix in MATERIAL_DIFF_SUFFIXES and MATERIAL_DIFF_PRIVATE_KEY.search(text))
        else:
            found = MemoryBridge._sensitive_reason(text)
        if not found:
            try:
                validate_task_input(text)
            except SensitiveTaskInputError:
                found = True
        if found:
            raise WorkspaceError('material_sensitive',
                '任务材料可能包含凭据或登录资料，请改用不含凭据的材料；本次不派活。')
        return size, hashlib.sha256(content).hexdigest()

    @staticmethod
    def _readonly_tree(target):
        for dirpath, dirnames, filenames in os.walk(target):
            for name in filenames:
                os.chmod(Path(dirpath) / name, 0o444)
            for name in dirnames:
                os.chmod(Path(dirpath) / name, 0o555)

    def _stage_materials(self, record, materials, *, deny_video=False, file_groups=None):
        """派活前把声明材料复制进 任务记录/<记录>/材料/，副本只读。

        每份材料都要过：符号链接拒绝、排除 Git 和缓存元数据、总量上限、
        凭据类拒绝、复制前后 SHA-256 都与冻结值比对。任何一项不过就拒绝派活并写明原因，
        CLI 不会被调用。同一记录重新派发时复用校验过的副本。
        """
        from xiaoba_agentos.task_context import material_digest, material_manifest_digest
        declared = self.declared_materials(materials)
        if not declared: return []
        directory = self.workspace.ensure() / '任务记录' / record / '材料'
        if directory.is_symlink() or directory.parent.is_symlink():
            raise WorkspaceError('material_symlink', '材料副本目录不是此任务的独立目录，本次不派活。')
        directory.mkdir(mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
        staged, names = [], set()
        total_files, total_bytes = 0, 0
        for item in declared:
            source = Path(item['path'])
            if source.is_symlink():
                raise WorkspaceError('material_symlink',
                    '任务材料“%s”是符号链接，本次不派活。' % item['path'])
            if not source.exists():
                raise WorkspaceError('material_missing',
                    '任务材料“%s”不存在，本次不派活。' % item['path'])
            files, _ = material_inventory(
                source, file_limit=self.material_file_limit-total_files,
                byte_limit=self.material_byte_limit-total_bytes,
            )
            total_files += len(files)
            is_directory = source.is_dir()
            if deny_video:
                from xiaoba_agentos.media_review_materials import VIDEO_SUFFIXES
                if any(path.suffix.casefold() in VIDEO_SUFFIXES for path in files):
                    raise WorkspaceError('missing_materials',
                        '视频审查材料必须先经受控入口抽帧；不能向审查 CLI 裸传视频，请补材料或人工核查。')
            inspected = []
            for path in files:
                size, digest = self._material_refused(path, byte_limit=self.material_byte_limit-total_bytes)
                total_bytes += size
                inspected.append((path.relative_to(source), digest))
            # Compare SHA of the bytes checked above, not a second read of the
            # potentially changed source. Copy/reuse must equal this same SHA.
            inspected_sha = material_manifest_digest(inspected) if is_directory else inspected[0][1]
            if not item.get('sha256') or inspected_sha != item['sha256']:
                raise WorkspaceError('material_hash_mismatch',
                    '任务材料“%s”与冻结时的 SHA-256 不符，请重新声明并提交；本次不派活。' % item['path'])
            name = source.name
            while name in names:
                name += '-2'
            names.add(name)
            target = directory / name
            if target.is_symlink():
                raise WorkspaceError('material_symlink', '材料副本不能是符号链接，本次不派活。')
            if target.exists():
                verified, _ = material_inventory(
                    target, file_limit=self.material_file_limit, byte_limit=self.material_byte_limit)
                if material_digest(target) != item['sha256']:
                    raise WorkspaceError('material_hash_mismatch',
                        '任务记录里已有的材料副本“%s”与冻结时的 SHA-256 不符，本次不派活。' % name)
            else:
                # Copy only the concrete files already included in the frozen
                # inventory. Do not walk the source a second time to copy extras.
                temporary = directory / ('.staging-' + uuid.uuid4().hex)
                if is_directory:
                    temporary.mkdir(mode=0o700)
                    for path in files:
                        dest = temporary / path.relative_to(source)
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(path, dest, follow_symlinks=False)
                else:
                    shutil.copy2(source, temporary)
                verified, _ = material_inventory(
                    temporary, file_limit=self.material_file_limit, byte_limit=self.material_byte_limit)
                if material_digest(temporary) != item['sha256']:
                    raise WorkspaceError('material_hash_mismatch',
                        '任务材料“%s”复制后与冻结时的 SHA-256 不符，本次不派活。' % item['path'])
                if is_directory:
                    self._readonly_tree(temporary)
                    os.chmod(temporary, 0o555)
                else:
                    os.chmod(temporary, 0o444)
                paths = tuple(target / path.relative_to(temporary) for path in verified) if is_directory else (target,)
                os.rename(temporary, target)
                verified = paths
            staged.append(target)
            if file_groups is not None:
                file_groups.append(verified)
        os.chmod(directory, 0o555)
        return staged

    def _turn(self, instruction, context, timeout=None, kind='review', record_id=None,
              step_code=None, task_id=None, health_only=False, staged_refs_out=None):
        with self._serial:
            if self._retired:
                raise InteractiveError('session_closed', f'{self.label}节点已停用，本会话不再接收任务。')
            task_id = task_id or record_id or uuid.uuid4().hex
            step_code = step_code or ('HEALTH-01' if kind == 'test' else 'REVIEW-01')
            materials = json.loads(context)
            payload = {'task_id': task_id, 'step_code': step_code, 'model': self.model,
                       'instruction': instruction, 'context': materials}
            if kind == 'work':
                prior = self.workspace.previous_work(record_id or task_id, payload)
                if prior:
                    value, evidence = prior
                    if value is None:
                        raise InteractiveError('work_step_failed', '原任务步骤已失败并留有记录，不自动重跑。')
                    if staged_refs_out is not None:
                        from .workday import verified_staged_evidence_map
                        from .agent_workspace import checksum
                        prior_record = 'work-' + checksum(str(record_id or task_id).encode())[:24]
                        staged_refs_out.update(
                            verified_staged_evidence_map(self.workspace.path, prior_record, materials)
                        )
                    return value, dict(evidence, replayed=True)
            self.resource_identity()
            record = None
            call_id = uuid.uuid4().hex
            try:
                if self.pending_action: raise NativeWorkspaceConsent()
                self._workspace_lock = self.workspace.lock_session()
                directory = self.workspace.ensure()
                self.workspace.verify()
                record = self.workspace.begin(kind, record_id or task_id, payload)
                materials, media_packet = self._prepare_review_materials(materials) if kind == 'review' else (materials, None)
                groups = []
                staged = self._stage_materials(record, materials, deny_video=kind == 'review', file_groups=groups)
                if staged_refs_out is not None and staged:
                    staged_refs_out.update(staged_evidence_map(
                        self.declared_materials(materials), staged,
                        workspace_root=directory, record_dir=directory / '任务记录' / record,
                        file_groups=groups,
                    ))
                media_readback = self._media_readback(materials, staged, media_packet)
                ticket = self.workday.prepare(record, task_id, step_code, instruction, materials,
                    review=kind == 'review', health_only=health_only,
                    staged=tuple(path for group in groups for path in group),
                    prime_review_log=kind == 'work' and str(step_code).startswith('REVIEW-'))
                self._call_id = call_id
                self._state = 'running'
                self._start(directory, ticket, timeout, health_only)
                value, terminated = self._wait(ticket, timeout)
                self._turns += 1
                evidence = dict(self._evidence(call_id), reply_source='daily_worklog',
                                worklog=value['worklog'])
                if media_readback is not None:
                    evidence['media_materials'] = media_readback
                if terminated: evidence['process_terminated_after_receipt'] = True
                self.workspace.finish(record,
                    'execution_completed' if value['status'] == 'completed' else value['status'],
                    value, evidence)
                self._release()
                self._state = 'receipt_received'
                return value, evidence
            except NativeWorkspaceConsent:
                self.close()
                self._state = 'failed'
                raise
            except BaseException as exc:
                self._keep_failure_tail(exc)
                try:
                    if record and (not isinstance(exc, WorkspaceError) or exc.code in {
                            'worklog_receipt_invalid', 'worklog_task_mismatch', 'worklog_non_answer',
                            'worklog_path_invalid', 'worklog_limit', 'worklog_receipt_conflict'}):
                        self.workspace.finish(record, 'failed',
                            evidence=self._failure_evidence(exc, call_id),
                            reason=getattr(exc, 'code', type(exc).__name__))
                finally:
                    self.close()
                    self._state = 'failed'
                raise
            finally:
                if self._retired: self.close()

    # -- the interface the callers already use -------------------------------

    def test_resource(self, plan, challenge):
        value, evidence = self._turn('本任务只验证文件写回通道，不要求你执行系统健康检查或诊断。'
            '主入口负责根据写回结果判断健康，你只需用文件读写工具将给定内容写入本卡指定的回执文件。'
            '步骤码只是关联编号，不需要查找其实现，不查历史任务或小八源码。'
            '既有治理要求保持；不为本卡运行命令、不联网、不做额外诊断，只写指定回执文件，不新建当日台账。'
            '回执正文只写材料中的challenge原文，不要JSON或代码围栏。',
            json.dumps({'challenge': challenge}, ensure_ascii=False), timeout=self._test_timeout_seconds,
            kind='test', record_id=challenge, health_only=True)
        if value['status'] != 'completed' or value['body'] != challenge:
            self.close()
            raise InteractiveError('challenge_mismatch', '文件回执未完成本次健康挑战；没有标记可用。')
        return dict(evidence, output=value['body'])

    def initialize_workday(self, health_evidence, task_id):
        value, evidence = self._turn('主入口已核验前一步健康检测通过。由你新建或沿用当日工作Markdown，'
            '只追加本次开工记录，保留原记录。回执正文只写材料中的challenge原文，不用JSON。',
            json.dumps({'challenge': 'WORKDAY_READY', 'health_check': health_evidence},
                       ensure_ascii=False), timeout=self._test_timeout_seconds, kind='test',
            record_id=task_id, step_code='WORKDAY-INIT')
        if value['status'] != 'completed' or value['body'] != 'WORKDAY_READY':
            self.close()
            raise InteractiveError('workday_initialization_failed',
                '健康检测通过，但当日工作台账初始化未完成。')
        return evidence

    def run(self, card):
        staged_refs = {}
        value, evidence = self._turn(REVIEW_RUN_INSTRUCTION,
            json.dumps(card, ensure_ascii=False), record_id=card.get('assignment_id'),
            task_id=card.get('task_id') or card.get('review_request_id'),
            step_code=card.get('step_code'), staged_refs_out=staged_refs)
        return parse_review_receipt(value, card, evidence, staged_refs=staged_refs)

    def run_task(self, task_id, step_code, instruction, materials, attempt=0):
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError('需要明确授权的工作内容和范围')
        # 用户恢复冻结任务后，失败那一侧要重跑：每次恢复开一条新记录，不复用失败记录。
        record_id = task_id + '-' + step_code + ('-resume%d' % attempt if attempt else '')
        staged_refs = {}
        value, evidence = self._turn(instruction, json.dumps(materials, ensure_ascii=False),
            kind='work', task_id=task_id, step_code=step_code, record_id=record_id,
            staged_refs_out=staged_refs)
        raw_refs = value.get('evidence_refs', [])
        if staged_refs and isinstance(raw_refs, list):
            normalized = []
            for r in raw_refs:
                if isinstance(r, str):
                    mapped = staged_refs.get(strip_ref_anchor(r))
                    item = mapped if isinstance(mapped, str) else r
                elif isinstance(r, dict) and isinstance(r.get('ref'), str):
                    mapped = staged_refs.get(strip_ref_anchor(r['ref']))
                    item = {**r, 'ref': mapped} if isinstance(mapped, str) else r
                else:
                    item = r
                if item not in normalized:
                    normalized.append(item)
            refs = normalized
        else:
            refs = raw_refs
        return {'task_id': task_id, 'step_code': step_code, 'status': value['status'],
                'body': value['body'], 'metadata': value.get('metadata', {}),
                'evidence_refs': refs,
                'execution_evidence': evidence, 'score_assigned': False}


    def _prepare_review_materials(self, materials):
        """Preprocess the frozen video locally; the CLI receives only derivatives."""
        request = materials.get('media_review')
        if request is None:
            return materials, None
        required = {'version', 'route', 'source_video', 'workspace', 'basis_id',
                    'basis_sha256', 'model_read_verified'}
        if (not isinstance(request, dict) or set(request) != required or type(request.get('version')) is not int or request.get('version') != 1
                or request.get('route') != 'combined' or request.get('model_read_verified') is not False):
            raise WorkspaceError('missing_materials', '视频审查请求未绑定完整的混合路线依据，请补材料或人工核查。')
        ledger = getattr(self.workspace, 'ledger_store', None)
        candidate_id = materials.get('candidate_id')
        if ledger is None or not isinstance(candidate_id, str):
            raise WorkspaceError('missing_materials', '视频审查缺少可复验的当前依据来源，请人工核查。')
        with ledger.read_only() as db:
            row = db.execute('SELECT * FROM memory_candidates WHERE task_id=?', (candidate_id,)).fetchone()
            if row is None:
                raise WorkspaceError('missing_materials', '视频审查依据对应的候选已不存在，请人工核查。')
            from xiaoba_agentos.validation_basis import validate_basis
            try:
                basis = validate_basis(db, dict(row), basis_id=request['basis_id'])
            except (ValueError, KeyError, TypeError, OSError):
                raise WorkspaceError('missing_materials', '视频审查依据已撤回、过期或无法复验，请人工核查。') from None
        artifact = basis.get('artifact')
        if (basis.get('status') == 'revoked' or basis.get('basis_sha256') != request['basis_sha256']
                or basis.get('route') != 'combined' or not isinstance(artifact, dict)
                or {key: artifact.get(key) for key in ('path', 'sha256')} != request.get('source_video')
                or basis.get('real_task', {}).get('workspace') != request.get('workspace')):
            raise WorkspaceError('missing_materials', '视频审查依据或源素材已不再匹配当前任务，请人工核查。')
        from xiaoba_agentos.media_review_materials import prepare_video_review_materials
        packet = prepare_video_review_materials(request['source_video'], request['workspace'],
            route=request['route'], review_source=self.review_source)
        if packet.get('status') != 'ready':
            raise WorkspaceError('missing_materials', packet.get('reason') or '视频审查缺少可用材料，请人工核查。')
        source_path = request['source_video']['path']
        prepared = dict(materials)
        prepared['material_files'] = [item for item in materials.get('material_files', [])
            if not isinstance(item, dict) or item.get('path') != source_path] + packet['material_files']
        prepared['evidence_refs'] = [dict(item, ref='video-sha256:' + request['source_video']['sha256'])
            if isinstance(item, dict) and item.get('ref') == source_path else item
            for item in materials.get('evidence_refs', [])]
        prepared['media_review'] = {key: request[key] for key in
            ('version', 'route', 'basis_id', 'basis_sha256', 'model_read_verified')}
        prepared['media_review'].update(source_video_sha256=request['source_video']['sha256'],
            sampling='four deterministic frames; not exhaustive video coverage')
        return prepared, packet


    @staticmethod
    def _media_readback(materials, staged, packet):
        if packet is None:
            return None
        from xiaoba_agentos.task_context import material_digest
        declared = CliWorklogResource.declared_materials(materials)
        if len(declared) != len(staged):
            raise WorkspaceError('missing_materials', '视频派工材料副本数不符，停止派工。')
        copied = []
        derivative_paths = {item['path'] for item in packet['material_files']}
        for item, path in zip(declared, staged):
            if item['path'] not in derivative_paths:
                continue
            actual = material_digest(path)
            if path.is_symlink() or actual != item['sha256']:
                raise WorkspaceError('material_hash_mismatch', '视频派工材料回读哈希不符，停止派工。')
            copied.append({'path': str(path), 'sha256': actual})
        if len(copied) != len(derivative_paths):
            raise WorkspaceError('missing_materials', '视频派工材料未完整送达，停止派工。')
        return {'version': 1, 'status': 'staged_hash_verified',
                'source_video_sha256': packet['source_video']['sha256'],
                'files': copied, 'model_read_verified': False}
