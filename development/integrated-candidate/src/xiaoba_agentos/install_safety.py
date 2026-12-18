"""Strict, read-only macOS service and file ownership checks used by install-service."""
from __future__ import annotations

import fcntl
import hashlib
import os
import re
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


class ServiceStateError(RuntimeError):
    """The service or its configuration could not be proved safe to change."""


@dataclass(frozen=True)
class PlistSnapshot:
    data: bytes
    mode: int
    device: int
    inode: int


def plist_snapshot(path: Path) -> PlistSnapshot | None:
    """Read and identify only a stable, regular, non-symlink destination."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ServiceStateError(f"无法确认服务配置文件：{path}（{type(exc).__name__}）") from exc
    with os.fdopen(fd, "rb") as handle:
        before = os.fstat(handle.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ServiceStateError(f"服务配置不是普通文件：{path}")
        data = handle.read()
        after = os.fstat(handle.fileno())
    try:
        current = path.lstat()
    except OSError as exc:
        raise ServiceStateError(f"读取过程中服务配置已变化：{path}") from exc
    signature = lambda s: (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    if signature(before) != signature(after) or signature(after) != signature(current):
        raise ServiceStateError(f"读取过程中服务配置已变化：{path}")
    return PlistSnapshot(data, stat.S_IMODE(after.st_mode), after.st_dev, after.st_ino)


def require_plist(path: Path, expected: PlistSnapshot | None) -> None:
    if plist_snapshot(path) != expected:
        raise ServiceStateError(f"服务配置已被其他操作替换；保留现场，不覆盖：{path}")


def staged_plist(path: Path, data: bytes, mode: int, phase: str) -> Path:
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.{phase}-", dir=path.parent)
    target = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            if handle.write(data) != len(data):
                raise OSError("short plist write")
            handle.flush()
            os.fsync(handle.fileno())
        return target
    except BaseException:
        target.unlink(missing_ok=True)
        raise


@contextmanager
def install_lock(runtime: Path):
    """Use the same existing runtime-directory lock as the release switch."""
    fd = os.open(runtime, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ServiceStateError("安装或发布切换正在进行；未更改服务") from exc
        yield
    finally:
        os.close(fd)


def launchd_loaded(result: subprocess.CompletedProcess) -> bool:
    if result.returncode == 0:
        return True
    if (result.returncode == 113 and not result.stdout.strip()
            and "Could not find service" in result.stderr):
        return False
    raise ServiceStateError(f"无法核实 LaunchAgent 是否存在（launchctl={result.returncode}）")


def launchd_field(result: subprocess.CompletedProcess, field: str) -> str | None:
    # launchctl print indents top-level fields once and nested fields more deeply.
    escaped = re.escape(field)
    matches = re.findall(rf"^(?:\t| {{0,4}}){escaped} = ([^\r\n]+)$", result.stdout, re.MULTILINE)
    return matches[0].strip() if len(matches) == 1 else None


def verify_launchd_job(result: subprocess.CompletedProcess, destination: Path, runner: Path) -> int | None:
    if launchd_field(result, "path") != str(destination) or launchd_field(result, "program") != str(runner):
        raise ServiceStateError("LaunchAgent 注册路径或 Runner 不符；不启停未知服务")
    value = launchd_field(result, "pid")
    if value is None:
        if launchd_field(result, "state") == "running":
            raise ServiceStateError("LaunchAgent 报运行但无法确认 Runner PID")
        return None
    if not value.isdecimal() or int(value) <= 0:
        raise ServiceStateError("LaunchAgent 的 Runner PID 无法核实")
    return int(value)


def bound_workers(config_path: Path) -> list[tuple[int, int]]:
    """Return PID and PPID of the exact AgentOS CLI run invocation only."""
    result = subprocess.run(
        ["/bin/ps", "-ax", "-ww", "-o", "pid=,ppid=,command="],
        text=True, capture_output=True, timeout=8, check=False,
    )
    if result.returncode != 0:
        raise ServiceStateError(f"无法核实 Worker 进程（ps={result.returncode}）")
    ending = re.compile(r"\s-m\s+xiaoba_agentos\.cli\s+--config\s+"
                        + re.escape(str(config_path)) + r"\s+run\s*$")
    workers = []
    for line in result.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and ending.search(parts[2]):
            try:
                workers.append((int(parts[0]), int(parts[1])))
            except ValueError as exc:
                raise ServiceStateError("无法核实 Worker 的 PID/PPID") from exc
    return sorted(workers)


def require_config(config) -> None:
    if hashlib.sha256(config.path.read_bytes()).hexdigest() != config.config_sha256:
        raise ServiceStateError("安装配置已变化；保留现场，不启动或替换")


def fresh_worker(config, *, runner_pid: int, runtime: dict, started_after: float,
                 previous_pids: set[int], workers: list[tuple[int, int]]) -> bool:
    """Check process parentage and this invocation's config/database/code identity."""
    from .config import file_identity, same_file_identity

    pid = runtime.get("pid")
    started = runtime.get("started_at")
    generation = runtime.get("process_generation")
    if (runtime.get("ok") is not True or type(pid) is not int or pid in previous_pids
            or workers != [(pid, runner_pid)] or type(started) not in (int, float)
            or not started >= started_after or not isinstance(generation, str)
            or not generation.startswith(f"{pid}:") or not generation.split(":", 1)[1]):
        return False
    config_path = config.path
    database = config.database_path
    return (runtime.get("config_path") == str(config_path.resolve())
            and runtime.get("config_sha256") == config.config_sha256
            and config.config_sha256 == hashlib.sha256(config_path.read_bytes()).hexdigest()
            and runtime.get("database_path") == str(database.resolve())
            and isinstance(runtime.get("database_identity"), dict)
            and runtime["database_identity"].get("exists") is True
            and same_file_identity(runtime["database_identity"], file_identity(database)))
