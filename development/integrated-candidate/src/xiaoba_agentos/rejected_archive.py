"""Read-only reconciliation of one previously published, finally rejected note."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from collections import Counter
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

from .memory import MemoryBridge


_TASK = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_LIMIT = 1_000_000
_DEFAULT_CATALOG = "70_复利规则/经验索引.md"


def _relative(value: str) -> Path:
    path = Path(value)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ValueError("笔记库相对路径无效")
    return path


@contextmanager
def _directory(path: Path):
    """Use pinned parent descriptors and never traverse a symlink."""
    if not path.is_absolute() or ".." in path.parts or path.anchor != "/":
        raise ValueError("核对路径必须是无上级跳转的绝对路径")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _identity(s: os.stat_result) -> dict:
    return {"dev": s.st_dev, "ino": s.st_ino, "mode": stat.S_IMODE(s.st_mode)}


def _signature(s: os.stat_result) -> tuple:
    return (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_nlink)


def _file(fd: int, name: str) -> tuple[dict | None, bytes | None]:
    try:
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return None, None
    with os.fdopen(handle, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > _LIMIT:
            raise ValueError("核对对象不是单链接普通文件，或超过 1,000,000 字节")
        blob = stream.read(_LIMIT + 1)
        after = os.fstat(stream.fileno())
    visible = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if (len(blob) != before.st_size or len(blob) > _LIMIT
            or _signature(before) != _signature(after) or _signature(after) != _signature(visible)):
        raise ValueError("文件在核对时已变化，请重跑计划")
    return {**_identity(after), "sha256": hashlib.sha256(blob).hexdigest(), "size": len(blob)}, blob


def _field(lines: list[str], key: str) -> str:
    found = [line.partition(":")[2].strip() for line in lines if re.match(rf"^{key}[ \t]*:", line)]
    if len(found) != 1:
        return ""
    value = found[0]
    return value[1:-1] if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'" else value


def _belongs(blob: bytes, task_id: str) -> bool:
    lines = blob.decode("utf-8-sig").splitlines()
    if not lines or lines[0].strip() != "---":
        return False
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)
    head = lines[1:end]
    return (_field(head, "source_task_id") == task_id and _field(head, "type") == "experience"
            and _field(head, "status") in {"active", "revalidation_required"})


def _wiki_targets(text: str):
    for raw in re.findall(r"\[\[([^\]\r\n]+)\]\]", text):
        target = raw.split("|", 1)[0].split("#", 1)[0].strip()
        yield target[:-3] if target.endswith(".md") else target


def _links(blob: bytes, relative: Path) -> tuple[int, int]:
    name = relative.with_suffix("").as_posix()
    text = blob.decode("utf-8-sig")
    perfect_lines = sum(line.strip() == f"- [[{name}]]" for line in text.splitlines())
    # Treat aliases/heading/bare-name references as requiring manual inspection.
    refs = sum(target in {name, relative.stem} for target in _wiki_targets(text))
    return perfect_lines, refs


def _published_at_present(value: Any) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def _row(store: Any, task_id: str) -> dict:
    with store.read_only() as db:
        db.execute("BEGIN")
        if int(db.execute("PRAGMA user_version").fetchone()[0]) != store.DATABASE_SCHEMA_VERSION:
            raise ValueError("数据库结构不匹配；不初始化、不修复")
        row = db.execute(
            """SELECT c.task_id,c.status,c.published_path,c.published_at,c.evidence_sha256,c.updated_at
               FROM memory_candidates c JOIN tasks t ON t.id=c.task_id WHERE c.task_id=?""", (task_id,),
        ).fetchone()
        if row is None or row["status"] != "final_rejected":
            raise ValueError("只核对精确任务 ID 对应的 final_rejected 候选")
        if not row["published_path"] or not _published_at_present(row["published_at"]):
            raise ValueError("该任务没有可核实的历史发布路径和时间")
        review = db.execute(
            """SELECT id,decision,candidate_sha256 FROM memory_reviews
               WHERE task_id=? AND stage='final' ORDER BY created_at DESC,rowid DESC LIMIT 1""",
            (task_id,),
        ).fetchone()
        sha = str(row["evidence_sha256"])
        if (review is None or review["decision"] != "reject" or review["candidate_sha256"] != sha
                or not _SHA.fullmatch(sha)):
            raise ValueError("最新终审驳回回执未绑定当前候选证据哈希")
        return {**dict(row), "final_reject_review_id": review["id"]}


def plan(config: Any, store: Any, task_id: str, *, expected: str | None = None) -> dict:
    """Report one historical case with enough evidence to detect scene drift."""
    if not _TASK.fullmatch(task_id) or (expected is not None and not _SHA.fullmatch(expected)):
        raise ValueError("完整任务 ID 或计划 SHA-256 无效")
    with MemoryBridge(config, store)._publication_read_lock():
        row = _row(store, task_id)
        vault = Path(config.memory["obsidian_vault"]).expanduser()
        active = vault / _relative(config.memory["obsidian_subdir"])
        catalog = vault / _relative(config.memory.get("catalog_note", _DEFAULT_CATALOG))
        note = Path(row["published_path"]).expanduser()
        if not note.is_absolute() or note.parent != active or note.suffix != ".md" or note == catalog:
            raise ValueError("历史发布路径不属于配置的活动经验目录，或与索引文件冲突")
        archive_dir = config.runtime_dir / "memory-retired"
        archive = archive_dir / f"{task_id}.md"
        with _directory(note.parent) as fd:
            note_parent = _identity(os.fstat(fd))
            source_obj, source_bytes = _file(fd, note.name)
        with _directory(catalog.parent) as fd:
            catalog_parent = _identity(os.fstat(fd))
            catalog_obj, catalog_bytes = _file(fd, catalog.name)
        if catalog_bytes is None:
            raise ValueError("经验目录文件不存在，不能推断链接状态")
        exact_links, all_links = _links(catalog_bytes, note.relative_to(vault))
        with _directory(archive_dir.parent) as fd:
            runtime_obj = _identity(os.fstat(fd))
        archive_parent = archive_obj = None
        archive_matches = False
        other_names: list[str] = []
        try:
            with _directory(archive_dir) as fd:
                archive_parent = _identity(os.fstat(fd))
                archive_obj, archive_bytes = _file(fd, archive.name)
                archive_matches = archive_bytes is not None and _belongs(archive_bytes, task_id)
                other_names = sorted(name for name in os.listdir(fd)
                                     if name.startswith(task_id + "-") and name.endswith(".md"))
        except FileNotFoundError:
            if archive_parent is not None:
                raise
        source_matches = source_bytes is not None and _belongs(source_bytes, task_id)
        if _row(store, task_id) != row:
            raise ValueError("终审绑定在核对期间已变化，请重跑计划")

    problems = []
    if source_obj is not None and not source_matches:
        problems.append("source_task_identity_mismatch")
    if source_obj is None and archive_obj is None:
        problems.append("source_and_exact_destination_missing")
    if source_obj is not None and archive_obj is not None:
        problems.append("source_and_destination_both_present")
    if archive_obj is not None and not archive_matches:
        problems.append("destination_task_identity_mismatch")
    if other_names:
        problems.append("additional_historical_archives_require_manual_check")
    if all_links != exact_links or exact_links > 1:
        problems.append("catalog_links_not_a_single_plain_generated_line")
    if archive_parent and source_obj and archive_parent["dev"] != source_obj["dev"]:
        problems.append("archive_on_different_filesystem")
    status = ("conflict" if problems else
              ("archive_present_catalog_needs_reconciliation" if all_links else "archive_present_manual_verify")
              if archive_obj is not None else "active_note_requires_reconciliation")
    snapshot = {
        "receipt_version": 1, "task_id": task_id, "candidate_status": row["status"],
        "candidate_sha256": row["evidence_sha256"], "candidate_updated_at": row["updated_at"],
        "final_reject_review_id": row["final_reject_review_id"], "published_at": row["published_at"],
        "source": {"path": str(note), "parent": note_parent, "object": source_obj,
                   "matches_frontmatter": source_matches},
        "catalog": {"path": str(catalog), "parent": catalog_parent, "object": catalog_obj,
                    "exact_generated_links": exact_links, "referencing_links": all_links},
        "destination": {"path": str(archive), "runtime": runtime_obj, "parent": archive_parent,
                        "object": archive_obj, "matches_frontmatter": archive_matches,
                        "other_historical_filenames": other_names},
    }
    sha = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    command = f"xiaoba memory-rejected-archive {task_id} --plan"
    if expected is not None and expected != sha:
        return {"ok": False, "status": "plan_changed", "mode": "plan", "task_id": task_id,
                "writes_performed": 0, "apply_available": False, "plan_sha256": sha, "next": command}
    return {"ok": not problems, "status": status, "mode": "plan", "writes_performed": 0,
            "apply_available": False, "needs_manual_reconciliation": True, "plan_sha256": sha,
            **snapshot, "problems": problems,
            "verify_unchanged": f"{command} --expect-plan-sha256 {sha}",
            "handoff": [
                "请本人暂停该 Vault 的编辑、同步与索引操作，核对本单并复验同一计划摘要。",
                "核对原笔记、目录链接和目标对象；旧数据库的候选证据哈希不能证明归档字节等同曾发布版本。",
                "目标已占用、笔记身份不符、目录有并发编辑或非唯一链接时保留双方，不移动、不覆盖。"
                "当前工具不提供自动写入，避免旧归档逻辑变更原文或回写他人内容。",
                "独立确认归档后，核对原活动路径消失、归档原件在位、经验目录无引用，单独重建并验收 KnowLP。"
                "不重新终审，不执行 memory-retire，不改 final_rejected。",
            ]}


# Discovery is intentionally cheaper and less privileged than the single-item
# plan: only the bounded catalog is opened, never a note/archive body.
_LIST_LIMIT = 50
_ROW_WINDOW = 512
_LEGACY_SCAN_LIMIT = 4096
_MAX_SQLITE_ROWID = (1 << 63) - 1

_REASONS = {
    "invalid_task_id": "任务标识不是受支持的本机任务 ID，未读取对应文件。",
    "publish_time_unknown": "历史行缺少可核实的发布时间。",
    "final_reject_binding_unknown": "最新终审驳回未绑定到该候选的证据摘要。",
    "source_path_unbound": "历史路径不指向当前配置的活动经验目录，未沿此路径读取。",
    "source_entry_untrusted": "活动路径是符号链接、非普通文件或多链接对象，未打开。",
    "source_entry_unavailable": "无法核实活动目录或其文件项。",
    "destination_entry_untrusted": "归档目标是符号链接、非普通文件或多链接对象，未打开。",
    "destination_entry_unavailable": "无法核实归档目录或其文件项。",
    "source_and_destination_both_present": "活动位置和确切归档位置都有文件，不能认定哪个是原件。",
    "source_and_destination_both_missing": "两个确切文件项均未找到；仍不能断言数据丢失。",
    "legacy_archive_name_present": "发现该任务编号开头的其它归档文件名，需单项核对归属。",
    "legacy_archive_search_incomplete": "归档名称扫描达到上限或受权限限制，不能确认没有其它归档。",
    "catalog_unavailable": "经验目录缺失、不可读或超过上限，无法确认目录引用。",
    "catalog_still_links": "经验目录仍引用该历史笔记。",
    "catalog_reference_ambiguous": "经验目录有别名、标题链接、短链接或重复引用，需单项核对。",
    "archive_present_unverified": "目标文件存在，但没有当时发布原文的字节凭证；不能判定归档成功。",
}


def _inventory_rows(store: Any, after_rowid: int, limit: int) -> tuple[list, int, int | None]:
    with store.read_only() as db:
        db.execute("BEGIN")
        if int(db.execute("PRAGMA user_version").fetchone()[0]) != store.DATABASE_SCHEMA_VERSION:
            raise ValueError("数据库结构不匹配；不初始化、不修复")
        # A sparse result must not scan the entire database under a shared
        # publication lock. First bound the rowid window, then inspect it.
        positions = db.execute(
            "SELECT rowid FROM memory_candidates WHERE rowid>? ORDER BY rowid LIMIT ?",
            (after_rowid, _ROW_WINDOW + 1),
        ).fetchall()
        window = positions[:_ROW_WINDOW]
        if not window:
            return [], 0, None
        end = window[-1][0]
        matched = db.execute(
            """SELECT c.rowid AS position,c.task_id,c.published_path,c.published_at,c.evidence_sha256,
                      r.decision,r.candidate_sha256 AS rejected_sha256
                 FROM memory_candidates c NOT INDEXED
                 JOIN tasks t ON t.id=c.task_id
                 LEFT JOIN memory_reviews r ON r.rowid=(
                   SELECT rr.rowid FROM memory_reviews rr WHERE rr.task_id=c.task_id AND rr.stage='final'
                   ORDER BY rr.created_at DESC,rr.rowid DESC LIMIT 1
                 )
                WHERE c.status='final_rejected' AND c.rowid>? AND c.rowid<=?
                  AND (c.published_at IS NOT NULL OR (c.published_path IS NOT NULL AND c.published_path<>''))
                ORDER BY c.rowid LIMIT ?""", (after_rowid, end, limit + 1),
        ).fetchall()
        if len(matched) > limit:
            return matched[:limit], len(window), matched[limit - 1]["position"]
        return matched, len(window), end if len(positions) > len(window) else None


@contextmanager
def _inventory_dir(path: Path):
    with ExitStack() as stack:
        try:
            fd = stack.enter_context(_directory(path))
        except FileNotFoundError:
            yield None, "missing"
        except (OSError, ValueError):
            yield None, "unavailable"
        else:
            yield fd, "available"


def _entry_state(fd: int | None, parent_state: str, name: str) -> str:
    if fd is None:
        return parent_state
    try:
        entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unavailable"
    return ("present_unverified" if stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1
            else "untrusted")


def _inventory_catalog(catalog: Path) -> tuple[dict, dict, str]:
    with _inventory_dir(catalog.parent) as (fd, state):
        if fd is None:
            return {}, {}, state
        try:
            _, blob = _file(fd, catalog.name)
            if blob is None:
                return {}, {}, "missing"
            text = blob.decode("utf-8-sig")
        except (OSError, ValueError):
            return {}, {}, "unavailable"
    lines = Counter(line.strip() for line in text.splitlines())
    refs = Counter(_wiki_targets(text))
    return lines, refs, "available"


def _legacy_names(fd: int | None, state: str, tasks: set[str]) -> tuple[set[str], bool]:
    if fd is None:
        return set(), state == "missing"
    found = set()
    try:
        with os.scandir(fd) as entries:
            for i, entry in enumerate(entries):
                if i >= _LEGACY_SCAN_LIMIT:
                    return found, False
                if entry.name.endswith(".md"):
                    found.update(task for task in tasks if entry.name.startswith(task + "-"))
    except OSError:
        return found, False
    return found, True


def inventory(config: Any, store: Any, *, limit: int = 20, after_rowid: int = 0) -> dict:
    """List a bounded page of historical candidates without reading their note bodies."""
    if type(limit) is not int or not 1 <= limit <= _LIST_LIMIT:
        raise ValueError(f"limit 必须在 1 到 {_LIST_LIMIT} 之间")
    if type(after_rowid) is not int or not 0 <= after_rowid <= _MAX_SQLITE_ROWID:
        raise ValueError("after-rowid 不是有效的候选游标")
    vault = Path(config.memory["obsidian_vault"]).expanduser()
    active = vault / _relative(config.memory["obsidian_subdir"])
    catalog = vault / _relative(config.memory.get("catalog_note", _DEFAULT_CATALOG))
    archive = config.runtime_dir / "memory-retired"
    items = []
    catalog_state = "not_checked"
    legacy_complete = None
    with MemoryBridge(config, store)._publication_read_lock():
        rows, candidate_window, next_after = _inventory_rows(store, after_rowid, limit)
        has_more = next_after is not None
        if rows:
            lines, refs, catalog_state = _inventory_catalog(catalog)
            safe_tasks = {r["task_id"] for r in rows if isinstance(r["task_id"], str) and _TASK.fullmatch(r["task_id"])}
            with _inventory_dir(active) as (active_fd, active_state), _inventory_dir(archive) as (archive_fd, archive_state):
                legacy, legacy_complete = _legacy_names(archive_fd, archive_state, safe_tasks)
                for row in rows:
                    task = row["task_id"] if row["task_id"] in safe_tasks else None
                    reasons = []
                    source_state = destination_state = "not_checked"
                    link_count = None
                    note = Path(row["published_path"]).expanduser() if row["published_path"] else None
                    known_path = (note is not None and note.is_absolute() and note.parent == active
                                  and note.suffix == ".md" and note != catalog and ".." not in note.parts)
                    has_time = _published_at_present(row["published_at"])
                    candidate_sha = str(row["evidence_sha256"])
                    bound = (row["decision"] == "reject" and row["rejected_sha256"] == candidate_sha
                             and bool(_SHA.fullmatch(candidate_sha)))
                    if not task:
                        reasons.append("invalid_task_id")
                    if not has_time:
                        reasons.append("publish_time_unknown")
                    if not bound:
                        reasons.append("final_reject_binding_unknown")
                    if not known_path:
                        reasons.append("source_path_unbound")
                    if known_path and task:
                        source_state = _entry_state(active_fd, active_state, note.name)
                        if catalog_state == "available":
                            name = note.relative_to(vault).with_suffix("").as_posix()
                            link_count = refs[name] + refs[note.stem] if name != note.stem else refs[name]
                            exact = lines[f"- [[{name}]]"]
                            if link_count:
                                reasons.append("catalog_still_links")
                            if link_count != exact or exact > 1:
                                reasons.append("catalog_reference_ambiguous")
                    if task:
                        destination_state = _entry_state(archive_fd, archive_state, task + ".md")
                        if task in legacy:
                            reasons.append("legacy_archive_name_present")
                        if not legacy_complete:
                            reasons.append("legacy_archive_search_incomplete")
                    for label, state in (("source", source_state), ("destination", destination_state)):
                        if state in {"untrusted", "unavailable"}:
                            reasons.append(f"{label}_entry_{state}")
                    if source_state == destination_state == "present_unverified":
                        reasons.append("source_and_destination_both_present")
                    elif source_state == destination_state == "missing":
                        reasons.append("source_and_destination_both_missing")
                    elif destination_state == "present_unverified":
                        reasons.append("archive_present_unverified")
                    if catalog_state != "available":
                        reasons.append("catalog_unavailable")
                    items.append({
                        "task_id": task, "candidate_status": "final_rejected",
                        "historical_receipt_bound": bool(bound and has_time and known_path and task),
                        "source_entry": source_state, "destination_entry": destination_state,
                        "catalog_link_observations": link_count, "reasons": reasons,
                        "next": f"xiaoba memory-rejected-archive {task} --plan" if task and bound and has_time and known_path else None,
                    })
    reason_text = {code: _REASONS[code] for item in items for code in item["reasons"]}
    return {
        "ok": True, "mode": "list",
        "status": "listed" if items else "scan_page_empty" if has_more else "no_matching_rows",
        "writes_performed": 0, "apply_available": False, "limit": limit,
        "count": len(items), "candidate_window": candidate_window,
        "catalog_state": catalog_state, "legacy_name_scan_complete": legacy_complete,
        "has_more": has_more, "next_after_rowid": next_after,
        "next_page": f"xiaoba memory-rejected-archive --list --limit {limit} --after-rowid {next_after}"
                     if next_after is not None else None,
        "items": items, "reason_text": reason_text,
        "note": "此列表仅检查带历史发布线索的终审驳回行、文件项元数据与经验目录；"
                "不读笔记或归档正文；存在不等于已核实。分页不是跨页快照。",
    }
