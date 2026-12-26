"""A durable pending marker for the three separately replaced KnowLP artifacts.

Only writers using this guard are serialized. It does not freeze the Vault
and is not a substitute for checking a read's generation before and after.
A failure leaves a recognized marker for the next complete verified rebuild.
An unrecognized marker is neither adopted nor removed.
"""

from __future__ import annotations

import errno
import fcntl
import os
import re
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

MARKER_NAME = ".generation.pending"
GRAPH_ARTIFACTS = ("dual_graph.json", "meta_index.json", "deep_extraction_prep.json")
_PREFIX = b"xiaoba-knowlp-generation-v1 "
_PATTERN = re.compile(re.escape(_PREFIX) + rb"([0-9a-f]{32})\n")


class GenerationError(RuntimeError):
    """An index generation cannot safely start or be marked as complete."""


def generation_pending(graph_dir: Path) -> bool:
    """Do not open or modify any file; inability to establish absence is pending."""
    try:
        (Path(graph_dir) / MARKER_NAME).lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _inode(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _stage_name(token: str) -> str:
    return f".generation.{token}.tmp"


def _read_marker(directory: int) -> tuple[tuple[int, int], str]:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(MARKER_NAME, flags, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
                raise GenerationError("未识别的 KnowLP 待恢复标记，原样保留，请人工核对")
            if not 0 < info.st_size < 128:
                raise GenerationError("KnowLP 待恢复标记格式无效，原样保留，请人工核对")
            match = _PATTERN.fullmatch(os.read(fd, 128))
            if match is None or info.st_size != len(match.group(0)):
                raise GenerationError("KnowLP 待恢复标记格式无效，原样保留，请人工核对")
            token = match.group(1).decode("ascii")
        finally:
            os.close(fd)
        named = os.stat(MARKER_NAME, dir_fd=directory, follow_symlinks=False)
        if (
            _inode(named) != _inode(info) or named.st_mtime_ns != info.st_mtime_ns
            or named.st_ctime_ns != info.st_ctime_ns or named.st_size != info.st_size
        ):
            raise GenerationError("KnowLP 待恢复标记已变化，未清理")
        if named.st_nlink == 2:
            # A kill after publishing the marker but before unlinking its
            # private staging name leaves two links to the same marker.
            staged = os.stat(_stage_name(token), dir_fd=directory, follow_symlinks=False)
            if _inode(named) != _inode(staged):
                raise GenerationError("KnowLP 标记硬链接无法确认归属，未清理")
        elif named.st_nlink != 1:
            raise GenerationError("KnowLP 标记硬链接无法确认归属，未清理")
        return _inode(info), token
    except OSError as exc:
        raise GenerationError("KnowLP 待恢复标记无法核验，原样保留，请人工核对") from exc


def _publish_marker(directory: int) -> tuple[tuple[int, int], str]:
    token = uuid.uuid4().hex
    name = _stage_name(token)
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    identity = _inode(os.fstat(fd))
    try:
        with os.fdopen(fd, "wb") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(_PREFIX + token.encode("ascii") + b"\n")
            output.flush()
            os.fsync(output.fileno())
        # Publish a complete marker atomically. No truncate/replace fallback.
        os.link(name, MARKER_NAME, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
    except OSError as exc:
        raise GenerationError("无法原子登记 KnowLP 索引写入，未替换索引") from exc
    finally:
        _remove_owned_stage(directory, token, identity)
    os.fsync(directory)
    return _read_marker(directory)


def _remove_owned_stage(directory: int, token: str, identity: tuple[int, int]) -> None:
    name = _stage_name(token)
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return
    if _inode(info) != identity:
        raise GenerationError("KnowLP 私有暂存名现由其他对象占用，未清理")
    os.unlink(name, dir_fd=directory)


def _sync_artifacts(directory: int) -> None:
    for name in GRAPH_ARTIFACTS:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            info = os.fstat(fd)
            named = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or _inode(info) != _inode(named):
                raise GenerationError(f"KnowLP 产物未能核验为当前普通文件：{name}")
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def generation_write(graph_dir: Path) -> Iterator[None]:
    """Guard a complete write AND verification, including any failure rollback.

    On normal exit fsyncs the three artifacts and their directory before
    removing this writer's pending marker. Other exceptions leave the marker.
    """
    path = Path(graph_dir)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
                raise GenerationError("KnowLP 索引正在由另一进程更新，请稍后重试") from exc
            raise GenerationError("无法锁定 KnowLP 索引目录，未写入") from exc
        # Use this fd for the marker throughout. Refuse path changes before
        # yielding to a caller that will address the artifact directory by path.
        initial = _inode(os.fstat(directory))
        if _inode(path.lstat()) != initial:
            raise GenerationError("KnowLP 索引目录已变更，未写入")
        try:
            os.stat(MARKER_NAME, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            identity, token = _publish_marker(directory)
        else:
            identity, token = _read_marker(directory)
            os.fsync(directory)
        yield
        if _inode(path.lstat()) != initial:
            raise GenerationError("KnowLP 索引目录已变更，保留待恢复标记")
        _sync_artifacts(directory)
        os.fsync(directory)
        if _read_marker(directory) != (identity, token):
            raise GenerationError("KnowLP 待恢复标记不再属于本轮，未清理")
        _remove_owned_stage(directory, token, identity)
        os.unlink(MARKER_NAME, dir_fd=directory)
        os.fsync(directory)
    finally:
        os.close(directory)
