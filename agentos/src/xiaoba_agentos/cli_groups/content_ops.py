"""Content publication and derived-note synchronization commands."""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from ..config import AppConfig
from .. import cli as api


def content_index_command(config: AppConfig, args: Any) -> int:
    if args.command == "skill-review-prompt":
        return _locked_index_command(config, args)
    try:
        with api.MemoryBridge(config)._publication_lock():
            return _locked_index_command(config, args)
    except OSError as exc:
        api._print({"ok": False, "status": "blocked", "error": f"内容发布锁不可用：{type(exc).__name__}"}, True)
        return 1


def _locked_index_command(config: AppConfig, args: Any) -> int:
    """内容的发布动作。价值文件直接重建索引；技能走草稿、审查、发布三步，正式位置的技能不就地改。"""
    from .. import content_index

    try:
        if args.command == "knowledge-index-rebuild":
            index = content_index.build_knowledge_index(config.knowledge_index.parent)
            content_index.write_index(config.knowledge_index, index)
            return _finish_index_command(
                config, {"index": str(config.knowledge_index), "entries": len(index["entries"])}
            )
        override = None
        if args.entry is not None:
            try:
                override = json.loads(args.entry.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise content_index.ContentIndexError(f"技能条目文件不可读：{exc}") from exc
            if not isinstance(override, dict):
                raise content_index.ContentIndexError("技能条目文件必须是一个 JSON 对象")
        entry = content_index.draft_entry(config.skills_root, args.skill_id, args.draft, override)
        prompt = content_index.review_prompt(entry, args.draft)
        if args.command == "skill-review-prompt":
            print(prompt, end="")
            return 0
        from ..pool_dispatch import skill_publish_review_roster
        reviewers, independence_map = skill_publish_review_roster(config)
        problems = content_index.review_problems(
            config.database_path, args.review_task, prompt, reviewers, independence_map=independence_map,
        )
        result = {"ok": not problems, "skill": args.skill_id, "review_task": args.review_task, "index": str(config.skills_index)}
        if problems:
            result.update(status="blocked", problems=problems)
            api._print(result, True)
            return 1
        result["changes"] = content_index.publish_skill(config.skills_root, config.skills_index, entry, args.draft, args.review_task)
        return _finish_index_command(config, result)
    except (content_index.ContentIndexError, api.SkillRegistryError, OSError) as exc:
        api._print({"ok": False, "status": "blocked", "error": str(exc)}, True)
        return 1


def _finish_index_command(config: AppConfig, result: dict) -> int:
    # The index/skill write already committed. A later projection failure is
    # repairable by syncing again, not by repeating the original publication.
    code, notes = api._content_notes_sync_result(config, False)
    api._print({**result, "ok": code == 0, "committed": True,
            "status": "complete" if code == 0 else "notes_sync_pending",
            "notes_sync": notes, "retry": None if code == 0 else "content-notes-sync"}, True)
    return code


def content_notes_sync(config: AppConfig, verify_only: bool) -> int:
    from ..memory import KnowLPLocatorError, MemoryBridge as PublicationBridge
    try:
        bridge = PublicationBridge(config)
        lock = bridge._publication_read_lock() if verify_only else bridge._publication_lock()
        with lock:
            code, result = api._content_notes_sync_result(config, verify_only)
    except (RuntimeError, OSError) as exc:
        code, result = 1, {"ok": False, "status": "blocked", "error": f"内容笔记同步锁不可用：{str(exc) if isinstance(exc, KnowLPLocatorError) else type(exc).__name__}"}
    api._print(result, True)
    return code


def content_notes_sync_result(config: AppConfig, verify_only: bool) -> tuple[int, dict]:
    """Synchronize derived notes without reverting a later user save."""
    from .. import content_notes
    from ..index_generation import generation_pending
    from ..memory import resolve_knowlp_graph_dir

    try:
        skills = api.SkillRegistry(config).verify()
        knowledge = api.KnowledgeCatalog(config).verify()
        if not skills["ok"] or not knowledge["ok"]:
            return 1, {"ok": False, "status": "blocked",
                       "error": "技能索引或价值文件索引自检未通过，不生成笔记",
                       "problems": list(skills["problems"]) + list(knowledge["problems"])}
        vault = Path(str(config.memory["obsidian_vault"])).expanduser().resolve()
        notes = content_notes.derived_notes(config.skills_index, config.skills_root, config.knowledge_index)
        planned = content_notes.plan(vault, notes)
        graph = resolve_knowlp_graph_dir(config.memory)
    except (RuntimeError, OSError, ValueError, KeyError) as exc:
        return 1, {"ok": False, "status": "blocked", "error": f"笔记同步预检失败：{type(exc).__name__}"}

    result = {"ok": planned["ok"], "in_sync": planned["in_sync"], "notes": len(notes),
              "pending": [item["path"] for item in planned["writes"]], "problems": planned["problems"], "written": []}
    generation_incomplete = graph is not None and generation_pending(graph)
    if generation_incomplete:
        result.update(ok=False, in_sync=False, index_generation_pending=True)
    if verify_only or not planned["ok"] or (planned["in_sync"] and not generation_incomplete):
        return (0 if result["in_sync"] else 1), result

    previous = {}
    installed = {}
    planned["_installed"] = installed
    stage = "note_write"
    try:
        for item in planned["writes"]:
            target = vault / item["path"]
            snapshot = api._read_evidence(target)
            existed, original, _mode = snapshot
            if existed and original is None:
                raise content_notes.ContentNotesError(f"无法读取待同步笔记：{item['path']}")
            actual = hashlib.sha256(original).hexdigest() if original is not None else None
            if actual != item["expected_sha256"]:
                raise content_notes.ContentNotesError(f"计划后笔记有变更，请重新检查：{item['path']}")
            previous[item["path"]] = snapshot
        result["written"] = content_notes.apply(vault, planned)
        stage = "index_rebuild"
        api.MemoryBridge(config)._rebuild_and_verify_index(vault)
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        problems, retained, restored = [], [], []
        if isinstance(exc, content_notes.ContentNoteWriteConflict):
            problems.append(str(exc))
            for claimed in exc.retained:
                retained.append(api._retain_evidence_object(
                    claimed, exc.destination, None, config=config, task_id=None,
                    operation="content_notes.first_write", reason="笔记写入遇到并发修改",
                ))
        for path, (sha, dev, ino) in reversed(tuple(installed.items())):
            target = vault / path
            try:
                current = target.lstat()
                if target.is_symlink() or (current.st_dev, current.st_ino) != (dev, ino):
                    raise api.EvidenceRestoreError(f"{path} 已被另一份笔记替换，本轮未覆盖")
                retained.extend(api._restore_evidence(target, previous[path], sha, config=config,
                                                  operation="content_notes.sync"))
                restored.append(path)
            except api.EvidenceRestoreError as restore_error:
                retained.extend(restore_error.retained)
                problems.append(f"{path}：{restore_error}")
            except OSError:
                problems.append(f"{path}：路径已变更或无法读取，未覆盖，请手动核对")
        index_uncertain = isinstance(exc, api.MemoryRecoveryError)
        manual = bool(problems or index_uncertain)
        state = ("恢复未完成，保留并发更改，请人工核对" if manual else
                 "已恢复笔记原样（本轮写入的原文件对象可能需核对）" if installed else "未写入笔记")
        result.update(ok=False, in_sync=False, written=[path for path in installed if path not in restored],
                      status="manual_check" if manual else "sync_failed", stage=stage,
                      error_category=type(exc).__name__, error=f"笔记同步失败：{state}",
                      restored=restored, retained=retained, recovery_problems=problems,
                      index_recovery_required=index_uncertain)
        return 1, result
    result.update(ok=True, in_sync=True, pending=[])
    if generation_incomplete:
        result.update(index_generation_pending=False, index_rebuilt=True)
    return 0, result



