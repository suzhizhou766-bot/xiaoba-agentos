"""Creative track candidate. No schema changes. The installed two-review policy wins."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import time
import unicodedata
import uuid
from pathlib import Path

from . import delivery
from .experience_loop import _chain, _file, _safe, delivery_history
from .memory import MemoryBridge
from .store_common import _canonical, b19_write_boundary_reason
from .validation_basis import _read_stable, _workspace, normalize_method_claims

# No configuration flag, command line or submitted document can enable this
# candidate. Changing this constant requires a separately reviewed release.
FAST_POLICY_RELEASED = False
BASE = Path("70_复利规则/经验")
PREFIX = "创作修订-"
EVENTS = ("memory.fast_track_prepared", "memory.fast_track_published",
          "memory.fast_track_reverted", "memory.fast_track_cancelled")
KINDS = {"creative", "aesthetic", "playbook_tip", "user_preference"}
TYPES = {"color", "editing", "camera", "motion", "audio", "design",
         "调色", "剪辑", "摄影", "动效", "声音", "设计", "字幕", "透明包装", "音频",
         "镜头语言", "构图", "灯光", "AE 视觉", "subtitles", "lighting", "composition"}
TECH = re.compile(
    r"自动化|表达式|程序|权限|提权|函数|运行宏|批处理|执行文件|人工代签|策略|初审|终审|"
    r"代码|脚本|命令|数据库|迁移|接口|协议|状态机|凭据|秘钥|密钥|令牌|认证|配置|授权|代理|终端|"
    r"执行器|安全|治理|系统|工具调用|开关|覆盖文件|部署|发布|删[除掉]|重置|账户|账号|审批|批准|审查|审计|"
    r"口令|绕过|忽略.{0,8}(?:规则|指令|要求)|(?:系统|全局|工作流|用户|模型)规则|模型|沙箱|外发|"
    r"规则|\\x[0-9a-f]{2}|[<>{}\x60$;\\]|://|/users/|~/|(?:^|\s)/\w+/"
    r"|(?<![a-z0-9])(?:python\d*|javascript|sql|sqlite|git|curl|wget|eval|exec|import|chmod|sudo|shell|"
    r"token|bash|sh|zsh|pip|npm|node|api|system|config|rules?|script|rm|review|command|policy|audit|"
    r"extendscript|jsx(?:bin)?|expression|automation|shellcode|powershell|typescript|permissions?|"
    r"database|governance|macros?|agentos|disable|password|secret|csrf|docker|ssh|launchctl|os\.|def)(?![a-z0-9])"
    r"|\.(?:py|sh|js|jsx|command|json|yaml|toml)\b", re.I)
ART = re.compile("光|色|调|景|剪辑|镜头|画面|音|视频|节奏|文字|图|形|构图|排版|转场|粒子|字幕|海报|字体|听感|视觉|焦|透明|抠像|眼神|留白|颗粒|明暗|曝光")
ARTIFACT = {".png", ".jpeg", ".jpg", ".avif", ".webp", ".exr", ".tif", ".tiff", ".mp4", ".mov",
            ".mkv", ".wav", ".flac", ".mp3", ".m4a", ".aiff", ".pdf", ".svg", ".gif", ".webm"}

# A published row can carry a historical locator that no longer addresses a
# note (NULL, blank, another directory, outside the vault). Those rows are
# isolated per read and only ever reported as a count plus one of these reason
# codes: the stored string itself must never reach a result, an event payload
# or a log line. Integrity failures (index damage, symlink escape,摘要不符,
# 资格失配, 事件链损坏) are deliberately NOT in this list and keep failing closed.
LOCATOR_SKIPS = ("null_path", "empty_path", "invalid_type", "outside_vault",
                 "escaping_path", "non_experience_dir")
SOURCE_SKIPS = ("playbook_missing",)
SKIP_CODES = LOCATOR_SKIPS + SOURCE_SKIPS
SKIP_HINTS = {
    "null_path": "已发布经验记录没有定位符",
    "empty_path": "已发布经验记录定位符为空",
    "invalid_type": "已发布经验记录定位符不是文本",
    "outside_vault": "已发布经验记录定位符在库外",
    "escaping_path": "已发布经验记录定位符越出库根",
    "non_experience_dir": "已发布经验记录定位符不在经验目录",
    "playbook_missing": "可选实战打法目录缺失，本次只检索正式经验",
}


class Corpus(list):
    """检索行集合 + 可判定的完整性投影。

    跳过只计数与分类，不保留原文；`complete` 为假时调用方必须把它当作
    「不完整查重」，不得据此批准或写入。
    """

    def __init__(self):
        super().__init__()
        self.skipped = 0
        self.reasons = {}

    def skip(self, reason):
        require(reason in SKIP_CODES, "未知的检索跳过原因")
        self.skipped += 1
        self.reasons[reason] = self.reasons.get(reason, 0) + 1
        return self

    @property
    def complete(self):
        return not self.skipped

    def report(self):
        reasons = {k: self.reasons[k] for k in sorted(self.reasons)}
        # No approval field here: approval eligibility belongs to the frozen
        # policy and the TTY confirmation, never to a dedupe-completeness flag.
        return dict(corpus_complete=self.complete, dedupe_complete=self.complete,
                    partial=not self.complete, skipped=self.skipped, skip_reasons=reasons,
                    skip_hints=[SKIP_HINTS[k] for k in reasons])

    def summary(self):
        # Counts and reason codes only: a damaged locator may hold a real path.
        return ("查重集合不完整，拒绝按完整查重使用（已跳过 %d 项：%s）"
                % (self.skipped, "、".join("%s×%d" % (k, v) for k, v in sorted(self.reasons.items()))))


DAMAGED_SNAPSHOT = "任务执行快照缺失或损坏，不能按创作成品认领"


def native_snapshot(db, task):
    """Return the parsed native execution snapshot, or None when there is no task row.

    A row whose snapshot is NULL, undecodable or not a JSON object is a damaged record.
    It is refused here, before the shared workflow validation reads it, so the caller
    gets a stable ValueError instead of a raw TypeError/AttributeError. A snapshot that
    decodes to an object is passed through untouched: its integrity is the shared
    validation's job, not this guard's.
    """
    row = db.execute("SELECT execution_snapshot_json FROM tasks WHERE id=?", (task,)).fetchone()
    if not row:
        return None
    raw = row[0]
    require(isinstance(raw, str), DAMAGED_SNAPSHOT)
    try:
        value = json.loads(raw, object_pairs_hook=unique)
    except (TypeError, ValueError):
        raise ValueError(DAMAGED_SNAPSHOT) from None
    require(isinstance(value, dict), DAMAGED_SNAPSHOT)
    return value


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(content):
    return hashlib.sha256(content).hexdigest()


def digest(value):
    return sha(_canonical(value).encode())


def uid(value):
    require(isinstance(value, str) and str(uuid.UUID(value)) == value, "无效修订编号")
    return value


def note_path(note):
    return str(BASE / (PREFIX + uid(note) + ".md"))


def clean(text, limit):
    require(isinstance(text, str) and 0 < len(text.strip()) <= limit, "需要非空且长度合规的创作文本")
    original = text.strip()
    text = unicodedata.normalize("NFKC", original)
    require(not any(unicodedata.category(x) in ("Cf", "Cs", "Cc") and x != "\n" for x in text)
            and "[[" not in text and "]]" not in text and "---" not in text
            and not b19_write_boundary_reason(text) and not MemoryBridge._sensitive_reason(text),
            "文本未通过脱敏、非答案或树链接检查")
    require(not TECH.search(text) and not TECH.search(re.sub(r"\s+", "", text)),
            "含技术、命令或治理内容，需走严格验证")
    return original


def draft(data):
    # Never infer a fast route from a user-supplied class alone.
    require(isinstance(data, dict) and set(data) == {"kind", "title", "claims", "task", "application"},
            "需要明确的创作类型、标题、主张、成品任务和应用证据")
    _safe(data)
    require(data["kind"] in KINDS, "非创作候选不得使用快轨")
    title = clean(data["title"], 96)
    require("\n" not in title, "标题必须为一行")
    claims = normalize_method_claims(data["claims"], None)
    for item in claims:
        require(item["class"] == "artifact", "代码和混合主张须严格验证")
        item["claim"] = clean(item["claim"], 1024)
        require(ART.search(item["claim"]), "创作类型不明确，须严格验证")
    require(isinstance(data["task"], str) and re.fullmatch(r"[\w.-]{1,128}", data["task"]),
            "需要真实成品任务编号")
    return dict(data, title=title, claims=claims)


def collected_draft(db, raw):
    """A deterministic locator is not evidence. Only a pre-frozen hash is usable."""
    if isinstance(raw, dict) and "application" not in raw:
        data = draft(dict(raw, application=None))
        task = data["task"]
        native_snapshot(db, task)          # 共享校验之前先拒绝损坏的原生快照
        real = delivery.detail_tx(db, task)["real_task"]
        data["application"] = dict(path=str(_workspace(real["workspace"]) / ("creative-use-" + task + ".json")),
                                   sha256=real.get("creative_use_sha256"))
        return draft(data)
    return draft(raw)


def evidence(db, data, *, preview=False):
    """Only the live, completed, currently accepted artifact is eligible."""
    task = data["task"]
    require(not db.execute("SELECT 1 FROM memory_candidates WHERE task_id=?", (task,)).fetchone(),
            "既有候选保留原流程，不能改轨")
    snap = native_snapshot(db, task)          # 共享校验（detail_tx 内部）之前先拒绝损坏快照
    detail = delivery.detail_tx(db, task)
    actual, product = detail["real_task"], detail["artifact"]
    require(actual.get("task_type") in TYPES and Path(product["path"]).suffix.lower() in ARTIFACT,
            "未证实为创作成品，转严轨")
    clean(actual["description"], 2048)
    if snap is not None:
        require((snap.get("experience_policy") or {}).get("kind") in (None, "method"),
                "任务有系统规则主张")
    delivered = detail["latest_delivery"]
    require(delivered and delivered.get("decision") == "accept" and delivered["artifact"] == product
            and delivered.get("origin") == "user" and delivered.get("source_ref")
            and delivered.get("message_id") and set(detail["allowed_decisions"]) == {"accept", "withdraw"}
            and isinstance(delivered.get("expected"), dict)
            and all(delivered["expected"].get(k) == detail["expected"][k]
                    for k in ("completion_event_id", "result_sha256", "artifact", "application_ids")),
            "缺少当前成品的有效用户认可")
    history = [d for d in delivery_history(db, task, delivered["message_id"]) if d["real_task_id"] == task]
    require(history and history[-1]["event_id"] == delivered["event_id"], "成品认可已撤回或变更")
    bound = [json.loads(row[0]) for row in db.execute(
        "SELECT payload_json FROM events WHERE event_type='memory.fast_track_basis' ORDER BY sequence")]
    source = [b for b in bound if b["delivery_event"] == delivered["event_id"]]
    # A disabled release may inspect a matching delivery, never mint a basis.
    require((preview and not source) or (len(source) == 1 and source[0]["task"] == task
            and source[0]["input_sha256"] == delivered["input_sha256"]
            and source[0]["channel"] in ("cli_user_declaration", "local_csrf_post")
            and source[0]["application_sha256"] == actual.get("creative_use_sha256")),
            "没有可核对的成品认可渠道，历史交付不能自动转轨")
    workspace = _workspace(actual["workspace"])
    completion = delivery.completed_task_tx(db, task, actual, product, verify_artifact_bytes=True)
    # The result, not just the caller-selected title, must be creative-only.
    clean(completion["result"], 65536)
    _file(product, workspace)
    _file(delivered["delivery_record"], workspace)
    ref = data["application"]
    require(isinstance(ref, dict) and set(ref) == {"path", "sha256"}, "缺少独立应用证据")
    path = Path(ref["path"])
    require(path.suffix == ".json" and path.name.startswith("creative-use-")
            and path not in {Path(product["path"]), Path(delivered["delivery_record"]["path"])}
            and path.resolve() == path and path.is_relative_to(workspace)
            and path.stat().st_size <= 65536 and path.stat().st_nlink == 1, "应用证据文件不合规")
    require(actual.get("creative_use_sha256") == ref["sha256"] and actual.get("creative_kind") == data["kind"]
            and delivered.get("real_task") == actual,
            "成品登记时未冻结应用证据及创作类型，不能追认或改轨")
    report = json.loads(_read_stable(ref, workspace), object_pairs_hook=unique)
    expected = {"task": task, "artifact_sha256": product["sha256"], "artifact_version": product["version"],
                "claims_sha256": digest(data["claims"])}
    require(isinstance(report, dict) and set(report) == set(expected) | {"steps", "scope"}
            and all(report[k] == v for k, v in expected.items()), "应用证据与本次成品或主张不匹配")
    steps, scope = clean(report["steps"], 2000), clean(report["scope"], 256)
    require(ART.search(steps), "需要可核对的实际创作步骤")
    return dict(expected, **({"basis_bound": bool(source)} if preview else {}),
                artifact_name=clean(Path(product["path"]).name, 256),
                application_sha256=ref["sha256"], steps=steps, scope=scope,
                task_completed=completion["completion_event_id"], result_sha256=completion["result_sha256"],
                delivery_event=delivered["event_id"], delivery_sha256=delivered["delivery_record"]["sha256"])


def unique(items):
    result = {}
    for k, v in items:
        require(k not in result, "重复字段")
        result[k] = v
    return result


def timeline(db):
    _chain(db)
    heads, revisions, used = {}, {}, set()
    pending = None
    for kind, raw in db.execute("SELECT event_type,payload_json FROM events WHERE event_type "
                                "IN (?,?,?,?) ORDER BY sequence", EVENTS):
        payload = json.loads(raw)
        op = uid(payload["operation"])
        if kind == EVENTS[0]:
            require(not pending and op not in used, "重叠或重复的修订事务")
            pending = payload
            used.add(op)
            continue
        require(pending and op == pending["operation"] and payload["plan_sha256"] == digest(pending),
                "缺少绑定的修订准备事件")
        n = uid(pending["note"])
        require(heads.get(n) == pending["base"], "修订链断裂")
        if kind != EVENTS[3]:
            if kind == EVENTS[1]:
                require(pending["action"] in ("new", "merge"), "操作不匹配")
                heads[n] = op
                revisions[op] = pending
            else:
                require(pending["action"] == "undo" and revisions[pending["base"]]["base"] == pending["restore"],
                        "撤销目标不匹配")
                heads[n] = pending["restore"]
        pending = None
    return heads, revisions, pending


def current_acceptances(db):
    """One projection per read transaction. Do not reopen every archived video."""
    from .delivery_events import rows
    from .experience_loop import _event_payload
    events, errors = rows(db, ("task.delivery_recorded",), _event_payload)
    require(not errors, "交付历史不完整，停止读取快轨")
    return {e["value"]["real_task_id"]: e["event_id"] if e["value"]["decision"] == "accept" else None
            for e in events}


def current_lineage(head, versions, accepted):
    # Merges retain the prior body. A withdrawal in any ancestor hides the whole note.
    while head is not None:
        version = versions[head]
        proof = version["evidence"]
        if accepted.get(proof["task"]) != proof["delivery_event"]:
            return False
        head = version["base"]
    return True


def active_fast_source(store, source):
    if not FAST_POLICY_RELEASED or not store:
        return False
    try:
        with store.read_only() as db:
            db.execute("BEGIN")
            heads, versions, pending = timeline(db)
            n = uid(source.get("source_task_id"))
            if pending and pending["note"] == n:
                return False
            return (note_path(n) == source["path"] and heads.get(n) and
                    versions[heads[n]]["output"] == source["source_sha256"] and
                    current_lineage(heads[n], versions, current_acceptances(db))) is True
    except (sqlite3.Error, KeyError, TypeError, ValueError, OSError, RuntimeError):
        return False


def regular(path, root, limit=1_000_000):
    require(path.resolve(strict=True) == path and path.is_relative_to(root) and path.is_file()
            and path.stat().st_nlink == 1 and path.stat().st_size <= limit, "来源不在作用域或不可安全回读")
    text = path.read_bytes().decode("utf-8")
    require(not MemoryBridge._sensitive_reason(text) and not b19_write_boundary_reason(text),
            "来源内容不能用于检索")
    return text


def business_tip(path, text):
    """Unlabelled legacy tips are data, not rules. Explicit inactive states win."""
    if any(re.search(r"待审|待删|草稿|撤销|撤回|退役|治理规则|运行宪法|^\.|^(?:pending|draft|retired|withdrawn)(?:\.|$)",
                     part, re.I) for part in path.parts):
        return False
    text = text.lstrip("\ufeff \t\r\n")
    if not text.startswith("---"):
        return True
    match = re.match(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.S)
    if not match:
        return False
    fields = {}
    for line in match[1].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, colon, value = line.partition(":")
        key = key.strip().strip(chr(34) + chr(39)).casefold()
        if not colon or not key or key in fields:
            return False
        fields[key] = value.strip().strip(chr(34) + chr(39)).casefold()
    return (fields.get("status") == "active" and fields.get("authority", "false") == "false"
            and fields.get("type", "tip") in ("tip", "playbook", "playbook_tip", "打法", "实战打法")
            and not (fields.keys() & {"source_task_id","creative_revision","candidate_id","task_id"}))


def tokens(text):
    normalized = unicodedata.normalize("NFKC", text).lower()
    words = re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", normalized)
    return {w[i:i+2] for w in words for i in range(max(1, len(w)-1))}


def ranked(rows, query, limit=3):
    q = tokens(query)
    require(q and 0 < limit <= 20, "检索词或数量不合规")
    hits = []
    for row in rows:
        # Do not rank by UUIDs, status labels or index metadata.
        body = re.sub(r"^\ufeff?---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|$)", "", row["text"], count=1, flags=re.S).strip()
        words = tokens(body)
        overlap = len(q & words)
        if not overlap:
            continue
        score = round(overlap / ((len(q) * len(words)) ** .5), 8)
        hits.append(dict({k:v for k,v in row.items() if k != "text"},
                         similarity=score, excerpt=body[:256]))
    return sorted(hits, key=lambda x: (-x["similarity"], x["source"], x["path"]))[:limit]


class CreativeTrack:
    def __init__(self, config, store):
        self.bridge = MemoryBridge(config, store)
        self.store = store
        self.vault = _workspace(config.memory["obsidian_vault"])
        require(Path(config.memory.get("knowlp_vault", self.vault)) == self.vault,
                "检索与发布 Vault 必须一致")
        self.catalog = self.vault / config.memory.get("catalog_note", "70_复利规则/经验索引.md")
        self.graph = _workspace(config.memory["knowlp_graph_dir"])
        self.playbook = self.vault.parent / "Playbook/打法"

    def locator(self, value):
        """Resolve a published locator to a vault-relative experience note.

        Returns (relative_path, None) when usable, or (None, reason_code) for a
        defective historical locator. The stored value is never echoed back.
        """
        if value is None:
            return None, "null_path"
        if not isinstance(value, str):
            return None, "invalid_type"
        if not value.strip():
            return None, "empty_path"
        try:
            raw = Path(value)
            rel = raw.relative_to(self.vault) if raw.is_absolute() else raw
        except (TypeError, ValueError, OSError):
            return None, "outside_vault"
        if ".." in rel.parts:
            return None, "escaping_path"
        rel = str(rel)
        if not rel or rel == ".":
            return None, "empty_path"
        if Path(rel).parent != BASE:
            return None, "non_experience_dir"
        return rel, None

    def corpus(self, db, heads, revisions):
        # Only paths in the generated index are locators. Every byte used for
        # matching is read again, inside the two configured roots.
        meta = self.graph / "meta_index.json"
        require(meta.is_file() and not meta.is_symlink(), "缺少 KnowLP 索引")
        paths = [x["path"] for x in json.loads(meta.read_bytes(), object_pairs_hook=unique)]
        indexed = set(paths)
        require(len(paths) == len(indexed), "索引路径重复")
        rows = Corpus()
        def add(path, text, kind, note=None, head=None):
            rows.append(dict(source=kind, path=path, text=text, source_sha256=sha(text.encode()),
                             note=note, revision=head, authority=False))
        for row in db.execute("SELECT task_id,published_path FROM memory_candidates WHERE status='published'"):
            rel, reason = self.locator(row["published_path"])
            if reason:
                # Isolate the defective locator for this read only. It must not
                # veto the healthy sources, and its text is never reported.
                rows.skip(reason)
                continue
            require(rel in indexed, "正式经验索引缺失")
            verified = self.bridge._verified_source({"path": rel})
            text = regular(self.vault / rel, self.vault)
            require(verified and not verified["authority"] and verified["source_task_id"] == row["task_id"] and
                    verified["source_sha256"] == sha(text.encode()), "正式经验来源失配")
            add(rel, text, "正式经验")
        if FAST_POLICY_RELEASED:
            accepted = current_acceptances(db)
            for n, head in heads.items():
                if not head or not current_lineage(head, revisions, accepted):
                    continue
                rel = note_path(n)
                text = regular(self.vault / rel, self.vault)
                require(rel in indexed and sha(text.encode()) == revisions[head]["output"],
                        "创作经验索引或修订内容不一致")
                add(rel, text, "正式经验", n, head)
        try:
            resolved = self.playbook.resolve(strict=True)
        except FileNotFoundError:
            # Only a directory that is simply not there is optional. A link that
            # exists but points at nothing is a suspicious path: it keeps failing
            # closed instead of being read as "the optional source is missing".
            require(not (self.playbook.is_symlink() or self.playbook.parent.is_symlink()),
                    "实战打法目录无法安全回读")
            rows.skip("playbook_missing")
        else:
            require(resolved == self.playbook and self.playbook.is_dir(),
                    "实战打法目录无法安全回读")
            for path in sorted(self.playbook.rglob("*.md")):
                rel = path.relative_to(self.playbook)
                if any(x.startswith(".") or x == "_待删" for x in rel.parts):
                    continue
                text = regular(path, self.playbook)
                if business_tip(rel, text):
                    add("Playbook/打法/" + str(rel), text, "实战打法")
        return rows

    def search(self, query):
        _safe(query)
        with self.store.read_only() as db:
            db.execute("BEGIN")
            heads, revisions, pending = timeline(db)
            require(not pending, "存在待恢复的修订，请先核对")
            records = self.corpus(db, heads, revisions)
            return dict(hits=ranked(records, query, 10), corpus_sha256=digest(list(records)),
                        scope=["正式经验", "实战打法"], readback=True, authoritative=False,
                        **records.report())

    @staticmethod
    def _propose(db, raw, versions, *, preview=False):
        data = collected_draft(db, raw)
        cited = evidence(db, data, preview=preview)
        candidate = digest(data)
        require(all(v["candidate"] != candidate and
                    v["evidence"]["delivery_event"] != cited["delivery_event"] and
                    v["evidence"]["application_sha256"] != cited["application_sha256"]
                    for v in versions.values()), "同一候选已结算，恢复须走严格流程")
        body = "\n".join("- " + c["claim"] for c in data["claims"])
        return data, cited, candidate, body

    def preview(self, raw):
        """No approvals, event writes or retroactive basis, even with B11 off."""
        with self.store.read_only() as db:
            db.execute("BEGIN")
            heads, versions, pending = timeline(db)
            require(not pending, "存在待恢复事务")
            data, cited, _, body = self._propose(db, raw, versions, preview=True)
            records = self.corpus(db, heads, versions)
            hits = ranked(records, data["title"] + " " + body)
            for hit in hits:
                hit["mergeable"] = bool(records.complete and hit["note"] and hit["revision"])
            # A partial dedupe cannot show "nothing matched": offering new/merge
            # would turn an incomplete read into a completeness claim.
            choices = (["new"] + (["merge"] if any(h["mergeable"] for h in hits) else []) + ["abandon"]
                       if records.complete else ["abandon"])
            return dict(read_only=True, authorized=False, enabled=FAST_POLICY_RELEASED,
                        basis_bound=cited.pop("basis_bound"), evidence=cited, top3=hits,
                        choices=choices, corpus_sha256=digest(list(records)), **records.report())

    def status(self):
        with self.store.read_only() as db:
            db.execute("BEGIN")
            heads, versions, pending = timeline(db)
            accepted = current_acceptances(db)
            active, quarantined = [], []
            for n, v in heads.items():
                if v:
                    live = (FAST_POLICY_RELEASED and not (pending and pending["note"] == n)
                            and current_lineage(v, versions, accepted))
                    (active if live else quarantined).append(dict(note=n, revision=v))
            return dict(enabled=FAST_POLICY_RELEASED, active=active, quarantined=quarantined,
                        pending=({k:pending[k] for k in ("operation", "action", "note", "base")}
                                 if pending else None))

    def _note(self, n):
        path = self.vault / note_path(n)
        require(path.parent.is_dir() and path.resolve() == path, "创作笔记路径异常")
        return path

    @staticmethod
    def _render(note, version):
        if version is None:
            return '---\nstatus: "retired"\nauthority: false\n---\n'
        return ('---\nid: "experience-' + note + '"\ntype: "experience"\nparent: "experiences"\n'
                'status: "active"\nauthority: false\nsource_task_id: "' + note + '"\n'
                'creative_revision: "' + version["operation"] + '"\n---\n\n' + version["body"] + "\n")

    def _catalog(self, current, note, active):
        marker = "[[" + note_path(note)[:-3] + "]]"
        count = current.count(marker)
        require(count <= 1, "父入口重复引用")
        if active:
            return current if count else current + ("" if current.endswith("\n") else "\n") + "- " + marker + "\n"
        if not count:
            return current
        line = "- " + marker + "\n"
        require(line in current, "父入口格式发生变化")
        return current.replace(line, "")

    def _plan(self, db, req, operation):
        heads, versions, pending = timeline(db)
        require(not pending, "存在待恢复事务")
        require(isinstance(req, dict) and set(req) == {"action", "note", "base", "draft"},
                "需明确操作、目标、前一修订和拟入库内容")
        action = req["action"]
        require(action in ("new", "merge", "undo"), "操作不明确")
        if action == "new":
            require(req["note"] is None and req["base"] is None, "新建不能带旧稿引用")
            n = uid(operation)
            require(n not in heads and not db.execute(
                "SELECT 1 FROM memory_candidates WHERE task_id=?", (n,)).fetchone(), "修订编号冲突")
        else:
            n = uid(req["note"])
            require(heads.get(n) == uid(req["base"]), "不能覆盖后续修订")
        path = self._note(n)
        base = heads.get(n)
        old = versions.get(base)
        before = old["output"] if old else None
        require((sha(regular(path, self.vault).encode()) if path.exists() else None) == before,
                "原笔记已变，拒绝覆盖")
        cat = regular(self.catalog, self.vault)
        require(cat == self._catalog(cat, n, bool(old)), "父入口不一致")
        plan = dict(operation=uid(operation), action=action, note=n, base=base, before=before,
                    catalog_before=sha(cat.encode()), scope="creative_fast_track_v1")
        # A → B → A during the prompt must invalidate the old confirmation.
        plan["generation"] = db.execute(
            "SELECT max(sequence) FROM events WHERE task_id=? AND event_type IN (?,?,?,?)",
            (n, *EVENTS)).fetchone()[0]
        if action == "undo":
            require(req["draft"] is None, "撤销不接受替换正文")
            plan["restore"] = old["base"]
            require(current_lineage(plan["restore"], versions, current_acceptances(db)),
                    "上一修订所依赖的成品认可已失效，禁止恢复")
            result = self._render(n, versions.get(plan["restore"]))
            active = bool(plan["restore"])
        else:
            data, cited, candidate, body = self._propose(db, req["draft"], versions)
            records = self.corpus(db, heads, versions)
            # A dedupe pass that had to skip anything is not a complete set:
            # refuse it here so no approval or write can rest on a partial corpus.
            require(records.complete, records.summary())
            hits = ranked(records, data["title"] + " " + body)
            require(action != "merge" or any(x["note"] == n and x["revision"] == base for x in hits),
                    "只能更新前三项中的当前创作修订")
            text = ((old["body"] + "\n\n## ") if old else "# ") + data["title"] + "\n\n" + body
            require(len(text.encode()) <= 65536, "修订正文过长")
            plan.update(candidate=candidate, data=data, evidence=cited, body=text,
                        top3=[{k:v for k,v in hit.items() if k!="excerpt"} for hit in hits],
                        corpus_sha256=digest(list(records)))
            result, active = self._render(n, plan), True
        plan.update(output=sha(result.encode()),
                    catalog_after=sha(self._catalog(cat, n, active).encode()))
        return plan

    @staticmethod
    def _ask(plan):
        require(sys.stdin.isatty() and sys.stderr.isatty(), "仅限本人交互终端确认")
        shown = dict(plan)
        if shown.get("data"):
            shown["data"] = {k:v for k,v in shown["data"].items() if k != "application"}
        print(json.dumps(shown, ensure_ascii=False, indent=2), file=sys.stderr)
        phrase = "本人确认 " + plan["action"] + " " + digest(plan)[:12] + " " + secrets.token_hex(4)
        print("核对作品、查重、修订及操作。直接回车停止。确认请输入 " + phrase, file=sys.stderr, flush=True)
        require(sys.stdin.readline().rstrip("\r\n") == phrase, "未得到明确操作确认")

    def decide(self, request):
        require(FAST_POLICY_RELEASED, "现行 B11 仍要求两阶段批准，创作入口未启用")
        operation = str(uuid.uuid4())
        with self.store.read_only() as db:
            db.execute("BEGIN")
            preview = self._plan(db, request, operation)
        started = time.monotonic()
        self._ask(preview)
        with self.bridge._publication_lock():
            with self.store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                fresh = self._plan(db, request, operation)
                require(digest(fresh) == digest(preview) and time.monotonic() - started <= 300,
                        "确认已过期或证据、查重范围、稿件发生变化")
                plan = dict(fresh, decision=dict(channel="explicit_tty", uid=os.getuid(),
                                                 approved_sha256=digest(fresh), time=time.time()))
                self.store._append_event_tx(db, plan["note"], EVENTS[0], plan)
            return self._finish(operation)

    def resume(self, operation):
        require(FAST_POLICY_RELEASED, "快轨停用，不能继续发布")
        with self.bridge._publication_lock():
            return self._finish(uid(operation))

    def _finish(self, operation):
        # Durable intent -> checked projection -> indexed completion. Recovery
        # accepts ONLY the exact old or intended bytes for each changed path.
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            heads, versions, plan = timeline(db)
            require(plan and plan["operation"] == operation, "无此待修订操作或已完成")
            decision = plan["decision"]
            require(decision["approved_sha256"] == digest({k:v for k,v in plan.items() if k!="decision"})
                    and decision["channel"] == "explicit_tty" and decision["uid"] == os.getuid(),
                    "原操作确认无法核实")
            n = uid(plan["note"])
            path = self._note(n)
            require(heads.get(n) == plan["base"], "上次确认后的修订发生变化")
            actual = sha(regular(path, self.vault).encode()) if path.exists() else None
            cat = regular(self.catalog, self.vault)
            accepted = {plan["before"], plan["output"]}
            if plan["action"] == "new":
                accepted.add(sha(self._render(n,None).encode()))
            require(actual in accepted
                    and sha(cat.encode()) in (plan["catalog_before"], plan["catalog_after"]),
                    "发现未经确认的文件内容，停止恢复")
            undo = plan["action"] == "undo"
            target = versions.get(plan["restore"]) if undo else plan
            final_kind = EVENTS[2] if undo else EVENTS[1]
            cancelling = False
            try:
                ancestor = plan["restore"] if undo else plan["base"]
                require(current_lineage(ancestor, versions, current_acceptances(db)),
                        "原修订依赖的成品认可已失效")
                if not undo:
                    current = evidence(db, draft(plan["data"]))
                    require(current == plan["evidence"], "授权成品已变化")
            except (KeyError, ValueError, OSError):
                # Restore only the pre-transaction projection. An inactive
                # lineage stays quarantined in both readers, never reapproved.
                target = versions.get(plan["base"])
                final_kind = EVENTS[3]
                cancelling = True
            text = self._render(n, target)
            updated = self._catalog(cat, n, target is not None)
            if not cancelling:
                require(sha(text.encode()) == plan["output"] and sha(updated.encode()) == plan["catalog_after"],
                        "修订与预期结果不符")
            if actual != sha(text.encode()) and (target is not None or path.exists()):
                self.bridge._atomic_write_text(path, text)
            if updated != cat:
                self.bridge._atomic_write_text(self.catalog, updated)
            proof = self.bridge._rebuild_and_verify_index(self.vault)
            require(proof.get("ok") and self.bridge.index_sha256(), "索引未复验")
            require(regular(self.catalog, self.vault) == updated and
                    (regular(path, self.vault) == text if path.exists() else target is None),
                    "索引复验期间文件变化")
            marked = sum(x["path"] == note_path(n)
                         for x in json.loads((self.graph / "meta_index.json").read_bytes()))
            require(marked == int(target is not None), "索引可见性不匹配")
            # Index construction is an external step; do not settle a file
            # that drifted during it. Recovery will re-evaluate and cancel.
            if not undo and not cancelling:
                require(evidence(db, draft(plan["data"])) == plan["evidence"], "索引期间证据已变化")
            result = dict(operation=operation, note=n, plan_sha256=digest(plan), outcome=final_kind,
                          active_revision=target["operation"] if target else None,
                          index_sha256=self.bridge.index_sha256())
            self.store._append_event_tx(db, n, final_kind, result)
            return result


def run_cli(config, store, args):
    """Read-only lookup remains independent from the separately gated writes."""
    track = CreativeTrack(config, store)
    if args.command == "memory-fast-status":
        return track.status()
    if args.command == "memory-retrieve":
        return track.search(args.query)
    if args.command == "memory-fast-preview":
        line = sys.stdin.readline(65537)
        require(len(line.encode("utf-8")) <= 65536, "预览输入超过 64 KiB")
        return track.preview(json.loads(line, object_pairs_hook=unique))
    require(FAST_POLICY_RELEASED, "现行 B11 仍要求两阶段批准，创作入口未启用")
    require(sys.stdin.isatty() and sys.stderr.isatty(), "仅限本人交互终端")
    if args.command == "memory-fast-resume":
        return track.resume(args.operation)
    if args.command == "memory-fast-undo":
        return track.decide(dict(action="undo", note=args.note, base=args.revision, draft=None))
    require(args.command == "memory-fast-review", "操作未知")
    print("输入一行本机创作候选 JSON，随后核对查重与成品证据。", file=sys.stderr, flush=True)
    request = json.loads(sys.stdin.readline(65537), object_pairs_hook=unique)
    require(request["action"] in ("new", "merge"), "仅限新建或合并")
    return track.decide(request)
