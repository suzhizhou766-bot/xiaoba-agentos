"""任务卡台账：扫描任务卡目录、读写发卡台账、自动发现回执文件。

监看中心的“任务卡”页和宿主 Agent 用的 tools/taskcard.py 共用这一份逻辑。

- 任务卡就是任务卡目录里的 Markdown 文件（文件名以“卡N-”开头，第一行“# …任务卡 N：标题”）。
- 发卡台账是一个 JSONL 文件，每行一个事件：发卡、回执、退回、核对通过、完成、备注。
  只追加、不改写；状态取每张卡最新的事件。
- 没登记过的卡按卡里的“开始条件”推断：写着“现在可发”的算待发，写着“已完成”的算历史卡，其它算等待条件。
- 工作区里文件名带“回执”和“卡N”的 .md/.txt 文件当作自动发现的回执，比最近一次发卡更新就提示待核对。
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
import re
import stat
import time
from pathlib import Path

EVENTS = {
    "issue": "已发卡",
    "receipt": "回执待核对",
    "returned": "退回返工",
    "verified": "已核对",
    "done": "已完成",
    "note": None,          # 备注不改变状态
}
STATES = ("ready", "waiting", "issued", "receipt", "returned", "verified", "done", "history")
STATE_TEXT = {
    "ready": "待发", "waiting": "等待条件", "issued": "已发卡", "receipt": "回执待核对",
    "returned": "退回返工", "verified": "已核对", "done": "已完成", "history": "已完成（历史）",
}
EVENT_STATE = {"issue": "issued", "receipt": "receipt", "returned": "returned", "verified": "verified", "done": "done"}
ACTIONS = {
    "ready": ("issue",),
    "issued": ("receipt",),
    "receipt": ("verified", "returned"),
    "returned": ("issue",),
    "verified": ("done",),
}


class Conflict(ValueError):
    """The card or its evidence changed, or the requested transition is unavailable."""

CARD_FILE_RE = re.compile(r"^卡(\d+)-.+\.md$")
TITLE_RE = re.compile(r"^#\s*(.*?任务卡\s*(\d+)\s*[：:]\s*(.+?))\s*$")
VERSION_RE = re.compile(r"v\d+\.\d+\.\d+")
RECEIPT_CARD_RE = re.compile(r"卡\s*(\d+)(?!\d)")
RECEIPT_SUFFIXES = (".md", ".txt")
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".runtime", "_待删"}
MAX_TEXT = 256 * 1024
MAX_NOTE = 2000
MAX_LEDGER = 8 * 1024 * 1024


def _field(lines, name):
    prefix = name + "："
    for line in lines[:12]:
        if line.startswith(prefix):
            return line[len(prefix):].strip()
    return ""


def _hash_file(handle):
    digest = hashlib.sha256()
    for block in iter(lambda: handle.read(65536), b""):
        digest.update(block)
    return digest.hexdigest()


def _sha(path):
    with open(path, "rb") as handle:
        return _hash_file(handle)


def _file_revision(info):
    return [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size]


def _known_receipt_sha(path, revision):
    """Read the exact regular file observed in the receipt list."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as handle:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or _file_revision(before) != revision:
                raise Conflict("回执文件已变化，请刷新后核对")
            sha256 = _hash_file(handle)
            if _file_revision(os.fstat(fd)) != revision or _file_revision(path.lstat()) != revision:
                raise Conflict("回执文件已变化，请刷新后核对")
            return sha256
    except FileNotFoundError:
        raise Conflict("回执文件已变化，请刷新后核对") from None


def read_card(path):
    """解析一张卡的头部。认不出来（不是任务卡格式）返回 None。"""
    match = CARD_FILE_RE.match(path.name)
    if not match:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as handle:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                return None
            head = [handle.readline(MAX_TEXT).rstrip("\n") for _ in range(12)]
            if _file_revision(before) != _file_revision(path.lstat()):
                return None
    except OSError:
        return None
    title_match = TITLE_RE.match(head[0] if head else "")
    number = int(match.group(1))
    title = title_match.group(3) if title_match else path.stem.split("-", 1)[-1]
    if title_match and int(title_match.group(2)) != number:
        title = path.stem.split("-", 1)[-1]
    version = VERSION_RE.search(title) or VERSION_RE.search(path.name)
    return {
        "id": number,
        "title": title,
        "version": version.group(0) if version else "",
        "start": _field(head, "开始条件"),
        "who": _field(head, "适合谁接"),
        "path": str(path),
        "mtime": before.st_mtime,
        "size": before.st_size,
        "file_revision": _file_revision(before),
    }


def inferred_state(start):
    """只有写明“现在可发”才算待发；“…合并后可发”这类带条件的算等待条件。"""
    if "现在可发" in start:
        return "ready"
    if "已完成" in start:
        return "history"
    return "waiting"


class Ledger:
    """发卡台账（JSONL，只追加）。"""

    def __init__(self, path):
        self.path = Path(path) if path else None

    def events(self, handle=None):
        if handle is None:
            if self.path is None:
                return []
            try:
                with self.locked(write=False) as reader:
                    return self.events(reader)
            except FileNotFoundError:
                return []
        if os.fstat(handle.fileno()).st_size > MAX_LEDGER:
            raise ValueError("发卡台账超过 8 MB，请先归档旧记录")
        handle.seek(0)
        out = []
        for number, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeError):
                item = None
            timestamp = item.get("at") if isinstance(item, dict) else None
            if (isinstance(item, dict) and isinstance(item.get("event"), str)
                    and item["event"] in EVENTS and type(item.get("card")) is int
                    and item["card"] > 0 and type(timestamp) in (int, float)
                    and abs(timestamp) <= 253402300799 and math.isfinite(timestamp)):
                out.append(item)
            else:
                out.append({"bad_line": number})
        return out

    @contextmanager
    def locked(self, *, write):
        if self.path is None:
            raise ValueError("没有配置发卡台账")
        mode = (os.O_RDWR | os.O_APPEND | os.O_CREAT) if write else os.O_RDONLY
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, mode | os.O_NONBLOCK | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "r+b" if write else "rb", buffering=0) as handle:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("发卡台账不是普通文件")
            fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            yield handle

    def append(self, card, event, *, by="", to="", note="", path="", now=None):
        # The CLI uses this entry for trusted manual corrections and legacy events.
        record = self.record(card, event, by=by, to=to, note=note, path=path, now=now)
        with self.locked(write=True) as handle:
            if now is None:
                record["at"] = round(time.time(), 3)
            self.write(handle, record)
        return record

    @staticmethod
    def record(card, event, *, by="", to="", note="", path="", sha256=None, now=None):
        if event not in EVENTS:
            raise ValueError("未知事件：%s（可用：%s）" % (event, "、".join(EVENTS)))
        if type(card) is not int or card <= 0:
            raise ValueError("卡号必须是正整数")
        note = str(note or "").strip()
        if len(note) > MAX_NOTE:
            raise ValueError("备注不能超过 %d 字" % MAX_NOTE)
        record = {"at": round(now if now is not None else time.time(), 3), "card": card, "event": event}
        for key, value in (("by", by), ("to", to), ("note", note)):
            value = str(value or "").strip()
            if value:
                record[key] = value[:MAX_NOTE]
        if sha256 is not None:
            record.update(path=path, sha256=sha256)
        elif path:
            target = Path(path).expanduser().resolve()
            if not target.is_file():
                raise ValueError("回执文件不存在：%s" % target)
            record.update(path=str(target), sha256=_sha(target))
        if event == "receipt" and not path and not note:
            raise ValueError("登记回执需要回执文件或摘要")
        return record

    @staticmethod
    def write(handle, record):
        size = handle.seek(0, os.SEEK_END)
        prefix = b""
        if size:
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                prefix = b"\n"
        payload = prefix + (json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        if size + len(payload) > MAX_LEDGER:
            raise ValueError("发卡台账超过 8 MB，请先归档旧记录")
        try:
            if handle.write(payload) != len(payload):
                raise OSError("未能完整写入发卡台账")
            os.fsync(handle.fileno())
        except OSError:
            handle.truncate(size)
            raise


def scan_receipts(root, depth=3):
    """在 root 下（不超过 depth 层）找文件名带“回执”和“卡N”的 .md/.txt 文件，返回 {卡号: [文件]}。"""
    found = {}
    root = Path(root)
    if not root.is_dir():
        return found

    def walk(folder, level):
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        for entry in entries:
            name = entry.name
            if name.startswith(".") and name not in (".",):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if level < depth and name not in SKIP_DIRS:
                        walk(entry.path, level + 1)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if "回执" not in name or not name.endswith(RECEIPT_SUFFIXES):
                continue
            for number in {int(m.group(1)) for m in RECEIPT_CARD_RE.finditer(name)}:
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                found.setdefault(number, []).append({
                    "path": entry.path, "mtime": info.st_mtime, "name": name,
                    "file_revision": _file_revision(info),
                })

    walk(str(root.resolve()), 1)
    for items in found.values():
        items.sort(key=lambda item: (item["mtime"], item["path"]))
    return found


class Board:
    """把卡、台账、自动发现的回执合成页面要的数据。"""

    def __init__(self, card_dirs, ledger_path, receipt_root="", receipt_depth=3):
        self.card_dirs = [Path(item) for item in card_dirs]
        self.ledger = Ledger(ledger_path)
        self.receipt_root = Path(receipt_root) if receipt_root else None
        self.receipt_depth = int(receipt_depth)

    def cards(self):
        cards = {}
        for folder in self.card_dirs:
            if not folder.is_dir():
                continue
            for path in folder.iterdir():
                if path.is_symlink() or not path.is_file():
                    continue
                card = read_card(path)
                if card and card["id"] not in cards:
                    card["dir"] = str(folder)
                    cards[card["id"]] = card
        return cards

    def find_card(self, number):
        return self.cards().get(number)

    def ledger_warning(self):
        if self.ledger.path is None:
            return "没有配置发卡台账，任务卡仅供查看"
        if self.ledger.path.is_symlink() or (self.ledger.path.exists() and not self.ledger.path.is_file()):
            return "发卡台账路径需要指向普通文件"
        if not self.ledger.path.exists():
            return "尚无发卡台账。历史状态来自卡片文字，首次登记待发卡片时会创建台账。"
        return ""

    def snapshot(self):
        warning = self.ledger_warning()
        warnings = [warning] if warning else []
        writable = self.ledger.path is not None
        try:
            events = self.ledger.events()
        except (OSError, ValueError) as exc:
            events, writable = [], False
            warnings.append("发卡台账读不了：%s" % exc)
        return self._snapshot(events, warnings, writable=writable)

    def _snapshot(self, events, warnings, *, writable=True, card_number=None):
        cards = self.cards()
        bad = [item["bad_line"] for item in events if "bad_line" in item]
        if bad:
            writable = False
            warnings.append("发卡台账有 %d 行格式不对（第 %s 行），已跳过。网页暂不能登记。" %
                            (len(bad), "、".join(map(str, bad[:5]))))
        by_card = {}
        for item in events:
            if "card" in item:
                by_card.setdefault(item["card"], []).append(item)
        unknown = sorted(set(by_card) - set(cards))
        if unknown:
            warnings.append("台账里登记了找不到卡文件的卡：%s" % "、".join("卡 %d" % n for n in unknown))
        receipts = scan_receipts(self.receipt_root, self.receipt_depth) if self.receipt_root else {}
        if card_number is not None:
            cards = {card_number: cards[card_number]} if card_number in cards else {}

        rows = [self._row(card, by_card.get(number, []), receipts.get(number, []), writable)
                for number, card in cards.items()]
        rows.sort(key=lambda row: -row["id"])
        counts = {state: 0 for state in STATES}
        for row in rows:
            counts[row["state"]] += 1
        return {"ok": True, "cards": rows, "counts": counts, "warnings": warnings,
                "card_dirs": [str(item) for item in self.card_dirs],
                "ledger": str(self.ledger.path) if self.ledger.path else "", "generated_at": time.time()}

    @staticmethod
    def _row(card, history, receipts, writable):
        history = sorted(history, key=lambda item: item["at"])
        state, source = inferred_state(card["start"]), "inferred"
        issued_at = to = None
        last_check = 0.0
        for item in history:
            if item["event"] in EVENT_STATE:
                state, source = EVENT_STATE[item["event"]], "ledger"
            if item["event"] == "issue":
                issued_at, to = item["at"], item.get("to") or to
            if item["event"] in ("verified", "returned", "done", "receipt"):
                last_check = max(last_check, item["at"])
        registered = {item["path"]: item for item in history if isinstance(item.get("path"), str) and item["path"]}
        found = [dict(item, registered=item["path"] in registered) for item in receipts]
        fresh = [item for item in found
                 if issued_at and item["mtime"] > max(issued_at, last_check)
                 and item["file_revision"] != registered.get(item["path"], {}).get("file_revision")]
        allowed = ACTIONS.get(state, ())
        if fresh and state in ("issued", "returned"):
            allowed = ("receipt", "issue") if state == "returned" else ("receipt",)
            state, source = "receipt", "found"
        revision = hashlib.sha256(json.dumps(
            [card["path"], card["file_revision"], history, found],
            ensure_ascii=False, sort_keys=True,
        ).encode("utf-8")).hexdigest()
        receipt_events = [item for item in history if item["event"] == "receipt"]
        latest_receipt = max([item["at"] for item in receipt_events] + [item["mtime"] for item in found] or [0]) or None
        return dict(card, state=state, state_text=STATE_TEXT[state], state_source=source,
                    issued_at=issued_at, to=to, events=history, receipts_found=found,
                    receipt_options=fresh if writable and "receipt" in allowed else [], revision=revision,
                    allowed_events=list(allowed) if writable else [],
                    receipt_count=len(receipt_events) + sum(1 for item in found if not item["registered"]),
                    latest_receipt=latest_receipt,
                    updated=max([card["mtime"]] + [item["at"] for item in history] + [item["mtime"] for item in found]))

    def record_event(self, card, event, expected_revision, *, to="", note="", path=""):
        if type(card) is not int or card <= 0:
            raise ValueError("卡号必须是正整数")
        if not isinstance(event, str) or event not in EVENT_STATE:
            raise ValueError("未知任务卡操作")
        if not isinstance(expected_revision, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_revision):
            raise ValueError("需要当前任务卡版本")
        if any(not isinstance(value, str) or len(value) > limit
               for value, limit in ((to, MAX_NOTE), (note, MAX_NOTE), (path, 4096))):
            raise ValueError("接收人、说明或回执路径格式无效")
        if (to and event != "issue") or (path and event != "receipt"):
            raise ValueError("本操作不接受这些字段")
        if event == "issue" and not to.strip():
            raise ValueError("请填写任务卡接收人")
        if event == "returned" and not note.strip():
            raise ValueError("请填写退回原因")
        if event == "receipt" and not (path or note.strip()):
            raise ValueError("登记回执需要回执文件或摘要")
        if self.ledger.path is None:
            raise Conflict("没有配置发卡台账")
        if not self.ledger.path.exists():
            self._check_event(self.snapshot(), card, event, expected_revision, path)
        with self.ledger.locked(write=True) as handle:
            events = self.ledger.events(handle)
            snapshot = self._snapshot(events, [], card_number=card)
            row, receipt = self._check_event(snapshot, card, event, expected_revision, path)
            if event == "verified":
                self._check_registered_receipt(row)
            last_at = max((item["at"] for item in row["events"]), default=0)
            sha256 = _known_receipt_sha(Path(receipt["path"]), receipt["file_revision"]) if receipt else None
            record = self.ledger.record(card, event, by="监看中心", to=to, note=note, path=path,
                                        sha256=sha256, now=max(time.time(), last_at))
            if receipt:
                record["file_revision"] = receipt["file_revision"]
            self.ledger.write(handle, record)
            row = self._row(row, row["events"] + [record], row["receipts_found"], writable=True)
        return record, row

    def _check_event(self, snapshot, card, event, expected_revision, path):
        row = next((row for row in snapshot["cards"] if row["id"] == card), None)
        if row is None or row["revision"] != expected_revision:
            raise Conflict("任务卡、台账或回执已变化，请刷新后核对")
        if event not in row["allowed_events"]:
            raise Conflict("任务卡当前无法执行此操作，请刷新后核对")
        if not path:
            return row, None
        selected = next((item for item in row["receipt_options"] if item["path"] == path), None)
        if selected is None or self.receipt_root is None:
            raise PermissionError("只能登记本卡刚发现的回执文件")
        source = Path(path)
        try:
            root = self.receipt_root.resolve(strict=True)
            target = source.resolve(strict=True)
            if not source.is_relative_to(root) or target != source:
                raise PermissionError("回执路径已变化")
        except (FileNotFoundError, RuntimeError):
            raise Conflict("回执文件已变化，请刷新后核对") from None
        return row, selected

    @staticmethod
    def _check_registered_receipt(row):
        latest = next(item for item in reversed(row["events"]) if item["event"] == "receipt")
        path, expected = latest.get("path"), latest.get("sha256")
        if not isinstance(path, str) or not path or not isinstance(expected, str) or not expected:
            return
        try:
            target = Path(path)
            actual = _known_receipt_sha(target, _file_revision(target.lstat()))
        except OSError:
            raise Conflict("登记的回执文件已变化，可退回并登记新版回执") from None
        if actual != expected:
            raise Conflict("登记的回执文件已变化，可退回并登记新版回执")

    def readable(self, path):
        """页面只能读任务卡目录里的卡、台账里登记的回执和自动发现的回执。"""
        try:
            target = Path(path).resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if not target.is_file():
            return None
        for folder in self.card_dirs:
            try:
                if target.parent == folder.resolve() and CARD_FILE_RE.match(target.name):
                    return target
            except OSError:
                continue
        snapshot = self.snapshot()
        allowed = set()
        for row in snapshot["cards"]:
            allowed.update(item.get("path") for item in row["events"] if item.get("path"))
            allowed.update(item["path"] for item in row["receipts_found"])
        allowed = {str(Path(item).resolve()) for item in allowed if item}
        return target if str(target) in allowed else None

    def read_text(self, path):
        target = self.readable(path)
        if target is None:
            raise PermissionError("只能查看任务卡目录里的卡和已登记或自动发现的回执")
        size = target.stat().st_size
        with open(target, "rb") as handle:
            data = handle.read(MAX_TEXT)
        return {"ok": True, "path": str(target), "size": size, "truncated": size > MAX_TEXT,
                "sha256": _sha(target), "text": data.decode("utf-8", errors="replace")}
