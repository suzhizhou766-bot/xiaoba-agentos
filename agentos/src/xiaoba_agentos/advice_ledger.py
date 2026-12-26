"""建议命中账与执行者核对结论，只写既有事件链，绝不写审批或复用分。

日常路由（intake）和提交（submit）返回的 trial_suggestions 仍只是建议：
登记命中不等于采用，也不进入普通检索。本模块把“哪条候选在哪个路由／任务上被
命中、命中原因是什么”和“执行者据此作出的适用／不适用／待核对结论、对应的验证
任务或交付证据”落到既有 events 事件链，并原样读回。

边界：
- 不新增表、列或 schema 版本；只写 memory.advice_hit_recorded 与
  memory.advice_disposition_recorded 两种事件。
- 命中身份（hit_id）只由候选版本＋命中依据＋关键词决定；同一候选被两个真实任务
  以同样关键词命中时 hit_id 相同，所以结论、改判和证据一律再按“命中实际绑定的
  任务”分域（命中自带任务，纯路由命中按该路由唯一派生的任务补全）。
- 历史归属由 _classify 按链位序重放。锚点只定位命中，旧回执先匹配绑定再检查
  候选时序。路由任务按首次提交位序判定，后续补录不能证明先前归属。无法确认的
  事件逐条进入 problems，不充当后续改判、重放或绑定依据。
- 任务归属一经确立就锁定，优先级：命中自带绑定 → 该命中历史结论已确立的任务 →
  该路由唯一派生的任务。改判、重试和不带新证据的更新都必须保持该任务；换任务搬
  结论原子拒绝；同一条命中的历史彼此矛盾时不猜不覆盖，拒写并保留原历史。直答首次
  从交付取得任务身份不受影响。
- 定位命中时全部显式选择器按 AND 生效且必须唯一：路由与任务不属于同一条命中、
  或匹配到多条命中，一律歧义拒绝，不取“第一条”。
- 应用记录、已验收交付与回执声明的任务必须指向同一个任务；每条被引用的已验收
  交付还独立要求自身带有可解析的 real_task_id，并与命中绑定、声明任务、应用任务
  一起参与一致性与普通任务判定——与其列了几个应用、与判断是适用还是待核对／不适用
  无关，因此零应用的跨任务交付也进不来。其余冲突同上，一律原子拒绝。
- 应用记录只有「显式给出」和「按已验收交付反查」两种来源，先解析再共用同一套核验，
  且两个集合分开：本候选集合只用于选定唯一那条应用（0 条或多条即拒）；该交付
  application_ids 列出的全部同任务应用（可能属于别的候选）构成核验集合，逐条核
  归属任务、成品版本、成品与独立执行证据文件指纹。引用解析不到、跨任务或重复编号
  一律拒绝，不静默遗漏；不存在某一条路径少校验。
- 不创建或修改 memory_reviews / memory_reuse / memory.reuse_scored；未发布候选
  的命中与结论永远不计正式复用，正式复用总分只从既有 settlement 事件投影只读。
- 审计、审查、验证壳和发布验收任务不得充当核对来源；核对结论也不能替代经验
  初审、终审或发布决定。
- 旧数据（没有本账的事件、或只有旧应用记录）仍可读回：命中可从冻结快照回推，
  已有 memory.application_recorded 视为“适用（历史应用记录）”。

对外入口：
- record_hits(store, ...)            路由／提交阶段登记命中（幂等）
- record_suggestions(store, response) 日常链路上的尽力登记包装（坏了不挡路由）
- record_disposition(store, value)   执行者登记核对结论（按命中分域幂等，改判须带 revises）
- read_dispositions(store, ...)      只读回读候选 ID、命中原因、结论与证据
- read_dispositions_tx(conn, ...)    同一读法，供已有只读连接（show/交付视图）复用
"""
from __future__ import annotations

import sqlite3

HIT = "memory.advice_hit_recorded"
DISPOSITION = "memory.advice_disposition_recorded"
JUDGMENTS = {"applicable": "适用", "not_applicable": "不适用", "pending": "待核对"}
UNJUDGED = "未核对"
_MANY_TASKS = object()  # 一条路由派生出多个任务时的哨兵：不能猜，须改用任务型命中
_UNSUBMITTED_ONLY = object()  # 当前有任务行但没有提交证据，不能视作直答
_LIMIT = 200


def hit_identity(suggestion):
    """一次命中的稳定身份：候选正文版本 + 为什么被命中（跨路由可复算）。"""
    from .experience_workflow import digest
    value = suggestion if isinstance(suggestion, dict) else {}
    return digest({
        "candidate_id": str(value.get("candidate_id") or value.get("task_id") or ""),
        "candidate_sha256": str(value.get("candidate_sha256") or ""),
        "delivery_review_id": str(value.get("delivery_review_id") or ""),
        "match_basis": str(value.get("match_basis") or ""),
        "matched_keywords": sorted(str(item) for item in (value.get("matched_keywords") or [])),
    })


def _clean_ref(value, name, limit=128):
    from .experience_loop import _text
    text = _text(value, name).strip()
    if len(text) > limit:
        raise ValueError("text too long: " + name)
    return text


def _optional_ref(value, name, limit=128):
    if value is None or value == "":
        return None
    return _clean_ref(value, name, limit)


def _keyword_list(value):
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or len(value) > 32:
        raise ValueError("matched_keywords must be a bounded list")
    result = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > 64:
            raise ValueError("matched_keywords must be short nonempty strings")
        if item not in result:
            result.append(item)
    return result


def _text_list(value, *, limit, size=16):
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or len(value) > size:
        raise ValueError("field must be a bounded list")
    result = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > limit:
            raise ValueError("list items must be short nonempty strings")
        if item not in result:
            result.append(item)
    return result


def _hit_payload(suggestion, *, route_id, task_id, message_id):
    from .experience_loop import _safe
    if not isinstance(suggestion, dict):
        raise ValueError("a hit must be an object")
    candidate_id = _clean_ref(suggestion.get("candidate_id") or suggestion.get("task_id"), "candidate_id")
    row = {
        "version": 1,
        "hit_id": hit_identity(suggestion),
        "candidate_id": candidate_id,
        "candidate_sha256": _clean_ref(suggestion.get("candidate_sha256"), "candidate_sha256", 64),
        "delivery_review_id": _clean_ref(suggestion.get("delivery_review_id"), "delivery_review_id"),
        "problem_key": str(suggestion.get("problem_key") or ""),
        "match_basis": _clean_ref(suggestion.get("match_basis"), "match_basis", 32),
        "match_reason": _clean_ref(suggestion.get("match_reason") or "候选命中", "match_reason", 240),
        "matched_keywords": _keyword_list(suggestion.get("matched_keywords")),
        "negated_keywords": _text_list(suggestion.get("negated_keywords"), limit=64, size=8),
        "missing_conditions": _text_list(suggestion.get("missing_conditions"), limit=64, size=8),
        "classification": str(suggestion.get("classification") or "pending_candidate"),
        "validation_state": suggestion.get("validation_state"),
        "route_id": route_id,
        "task_id": task_id,
        "message_id": message_id,
        "normal_retrieval": False,
        "counts_as_formal_reuse": False,
    }
    _safe(row)
    return row


def _validate_hit_payload(_kind, value):
    for key in ("hit_id", "candidate_id", "candidate_sha256"):
        if not isinstance(value.get(key), str) or not value[key]:
            raise ValueError("invalid hit " + key)
    if value.get("normal_retrieval") is not False or value.get("counts_as_formal_reuse") is not False:
        raise ValueError("a hit record may never claim retrieval or reuse")


def _validate_disposition_payload(_kind, value):
    for key in ("disposition_id", "hit_id", "candidate_id", "checked_by", "judgment"):
        if not isinstance(value.get(key), str) or not value[key]:
            raise ValueError("invalid disposition " + key)
    if value["judgment"] not in JUDGMENTS:
        raise ValueError("invalid judgment")


def _records(conn, kind, validator):
    from .delivery_events import rows
    valid, problems = rows(conn, (kind,), validator)
    return ([dict(row, value=row["value"]) for row in valid], problems)


def _find_hit(conn, hit_id, candidate_id, route_id=None, task_id=None):
    """按命中身份＋全部显式选择器唯一定位命中行。

    选择器之间是 AND：同时给 route_id 和 task_id，就必须落在同一条命中上。
    匹配到多条时不做“取第一条”，直接歧义拒绝，免得把另一条路由／任务的命中当成本条。
    """
    records, _ = _records(conn, HIT, _validate_hit_payload)
    matching = [row for row in records if row["value"].get("hit_id") == hit_id
                and row["value"].get("candidate_id") == candidate_id]
    if route_id:
        matching = [row for row in matching if row["value"].get("route_id") == route_id]
    if task_id:
        matching = [row for row in matching if row["value"].get("task_id") == task_id]
    if len(matching) > 1:
        raise ValueError("hit is ambiguous across routes/tasks; pass the route_id and task_id of that hit")
    return matching[0] if matching else None


def _route_tasks(conn, route_id):
    """登记、当前派生和历史重放共用提交链，排除只有任务行的异常导入。"""
    order, _ = _route_evidence(conn, route_id)
    return [task for _, task in order]


def _is_review_task(conn, task_id):
    """有本地行才判定用途；宿主直办任务没有行，由命中绑定与实际证据文件核验兜底。"""
    if not task_id:
        return False
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        return False
    from .workflow import is_ordinary_user_task, verified_snapshot
    task = dict(row)
    try:
        snapshot = verified_snapshot(task)
    except (ValueError, KeyError, TypeError):
        raise ValueError("hit record requires a verifiable frozen task snapshot")
    return not is_ordinary_user_task(task, snapshot, conn)


def _hit_binding(value):
    """命中事件自己的绑定：登记它的那条路由或任务。"""
    return (value.get("route_id"), value.get("task_id"))


def _disposition_binding(value):
    """结论记录的命中绑定；旧事件没有这两列时返回空。"""
    return (value.get("hit_route_id"), value.get("hit_task_id"))


def record_hits(store, *, route_id=None, task_id=None, message_id=None, suggestions=None):
    """登记一次路由／提交冻结下来的候选命中；同一绑定重复登记不再追加。"""
    from .experience_loop import _chain
    route_id, task_id = _optional_ref(route_id, "route_id"), _optional_ref(task_id, "task_id")
    message_id = _optional_ref(message_id, "message_id", 256)
    if not route_id and not task_id:
        raise ValueError("a hit record needs the route or task it was frozen for")
    if not isinstance(suggestions, (list, tuple)):
        raise ValueError("suggestions must be a list")
    if len(suggestions) > 8:
        raise ValueError("too many suggestions to record")
    rows = [_hit_payload(item, route_id=route_id, task_id=task_id, message_id=message_id) for item in suggestions]
    recorded, duplicates = [], []
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        chain = _chain(conn)
        derived = _route_tasks(conn, route_id)
        if task_id and route_id and derived and task_id not in derived:
            # 选择器冲突：这条路由没有提交过这个任务，原子拒绝、不落任何事件。
            raise ValueError("hit selectors conflict; this route did not submit that task")
        scoped = [task_id] if task_id else derived
        if any(_is_review_task(conn, item) for item in scoped):
            # 审查隔离：审计、审查、验证壳和发布验收任务不进命中账（含纯路由命中）。
            return {"status": "skipped_review_task", "hits": [], "duplicates": [],
                    "route_id": route_id, "task_id": task_id,
                    "event_chain_head": chain["head"], "normal_retrieval": False,
                    "counts_as_formal_reuse": False}

        def bound(item):
            return bool(route_id and item.get("route_id") == route_id) or bool(
                task_id and item.get("task_id") == task_id)
        known = {item["value"].get("hit_id") for item in _records(conn, HIT, _validate_hit_payload)[0]
                 if bound(item["value"])}
        for row in rows:
            if not conn.execute("SELECT 1 FROM memory_candidates WHERE task_id=?", (row["candidate_id"],)).fetchone():
                # 已消失的候选不再补登记；命中账只记当时真实存在的候选。
                continue
            if row["hit_id"] in known:
                duplicates.append(row["hit_id"])
                continue
            known.add(row["hit_id"])
            store._append_event_tx(conn, row["candidate_id"], HIT, row)
            recorded.append(row["hit_id"])
    status = "recorded" if recorded else "already_recorded" if duplicates else "none"
    return {"status": status, "hits": recorded, "duplicates": duplicates,
            "route_id": route_id, "task_id": task_id,
            "event_chain_head": chain["head"], "normal_retrieval": False,
            "counts_as_formal_reuse": False}


def record_suggestions(store, response, *, route_id=None, task_id=None, message_id=None):
    """日常链路上的尽力登记：命中账坏了也不能挡住路由或提交本身。"""
    suggestions = (response or {}).get("trial_suggestions") or []
    if not suggestions:
        return None
    try:
        value = record_hits(store, route_id=route_id, task_id=task_id, message_id=message_id,
                            suggestions=suggestions)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error) as exc:
        value = {"status": "unavailable", "error": str(exc)[:240], "hits": [], "duplicates": []}
    response["advice_ledger"] = value
    return value


def _route_task(conn, route_id):
    """当前派生区分唯一任务、多解、仅异常行和真正直答。"""
    order, has_tasks = _route_evidence(conn, route_id)
    if not order:
        return _UNSUBMITTED_ONLY if has_tasks else None
    return order[0][1] if len(order) == 1 else _MANY_TASKS


def _route_evidence(conn, route_id):
    """返回各任务首次提交位序和路由是否有任务行。补录只改变提交序列，不改变行的存在。"""
    order, has_tasks = [], False
    if route_id:
        for sequence, task in conn.execute(
                "SELECT MIN(e.sequence), t.id FROM tasks t LEFT JOIN events e "
                "ON e.task_id=t.id AND e.event_type='task.submitted' "
                "WHERE t.route_decision_id=? GROUP BY t.id ORDER BY MIN(e.sequence)", (route_id,)):
            has_tasks = True
            if sequence is not None:
                order.append((int(sequence), task))
    return order, has_tasks


def _derived_at(order, sequence):
    """按任务 ID 去重后按链序截取。没有可证提交本身不足以证明直答。"""
    if not order or order[0][0] > sequence:
        return None
    if len(order) > 1 and order[1][0] <= sequence:
        return _MANY_TASKS
    return order[0][1]


def _hit_rows_for(conn, hit_id, rows=None):
    """该 hit_id 的全部命中行：命中事件身份、绑定、链位序与该路由的派生提交顺序。"""
    if rows is None:
        rows, _ = _records(conn, HIT, _validate_hit_payload)
    result = []
    for row in rows:
        if row["value"].get("hit_id") != hit_id:
            continue
        route, task = _hit_binding(row["value"])
        order, has_tasks = _route_evidence(conn, route)
        result.append({"event_id": row["event_id"], "route": route, "task": task,
                       "sequence": int(row["sequence"]), "created_at": float(row["created_at"]),
                       "order": order, "has_tasks": has_tasks})
    return result


def _evidence_binding(item):
    """结论事件能拿出的归属证据：新事件的绑定列优先，其次旧事件的 route_id/task_id。"""
    route, task = _disposition_binding(item)
    if route is None and task is None:
        recorded_route = item.get("route_id")
        recorded_task = item.get("task_id")
        route = recorded_route if isinstance(recorded_route, str) and recorded_route else None
        task = recorded_task if isinstance(recorded_task, str) and recorded_task else None
    return route, task


def _historical_task(row, sequence, established):
    """只继承这条命中已确认的任务，否则按本次结论的提交前缀判断。"""
    if row["task"]:
        return row["task"]
    if not row["has_tasks"]:
        return None  # 旧直答的兼容推断不充当其他回执的提交证据。
    return established.get(row["event_id"]) or _derived_at(row["order"], sequence)


def _legacy_candidates(available, item, sequence, established):
    """先按绑定和当时的派生排除不可能的行。弱证据仍须在完整链前缀中只有一条命中。"""
    scoped = _disposition_binding(item) != (None, None)
    route, task = _evidence_binding(item)
    for row in available:
        if route is not None and row["route"] != route:
            continue
        bound = _historical_task(row, sequence, established)
        if bound is not None and any(claim and claim != bound for claim in (task, item.get("task_id"))):
            continue
        if route is not None or (task and task == bound) or (not scoped and len(available) == 1):
            yield row


def _direct_evidence(row, item):
    """受信写入端在同一事务确认的直答事实只证明本事件，不反推其前序回执。"""
    return (item.get("hit_event_id") == row["event_id"] and item.get("route_tasks_absent") is True
            and bool(item.get("task_id")) and not row["task"]
            and _derived_at(row["order"], item["sequence"]) is None)


def _binding_proven(row, item, established):
    """同一命中的已证任务优先。后到提交、其他命中或仅有锚点均不能替代当时的证明。"""
    claims = [task for task in (item.get("task_id"), item.get("hit_task_id")) if task]
    if not claims:
        return True
    bound = _historical_task(row, item["sequence"], established)
    if bound is not None:
        return all(task == bound for task in claims)
    if not row["has_tasks"]:
        return True  # 兼容无任务行的旧直答，路由出现任务行后从头重放。
    return _direct_evidence(row, item) and all(task == claims[0] for task in claims)


def _judgment_content(item):
    """命中已定位后的核对内容。旧回执缺省的条件列表等同于空列表。"""
    return (item.get("task_id"), item.get("judgment"), item.get("checked_by"), item.get("reason"),
            item.get("missing_conditions") or [], item.get("verification_task_id"),
            item.get("application_id"), item.get("delivery_event_id"))


def _current_content(conn, latest, core, established, delivery_apps):
    """只在命中已唯一定位、归属及请求证据已核验后比较。旧事件的缺省值只在内存中补齐。"""
    if latest["candidate_id"] != core["candidate_id"] or (
            latest.get("candidate_sha256") and latest["candidate_sha256"] != core["candidate_sha256"]):
        raise ValueError("current judgment does not match the hit candidate version")
    current = dict(latest)
    current["checked_by"] = _clean_ref(latest["checked_by"], "checked_by")
    current["missing_conditions"] = _text_list(latest.get("missing_conditions"), limit=240)
    for key in ("application_id", "delivery_event_id", "verification_task_id"):
        current[key] = _optional_ref(latest.get(key), key)
    # 适用回执只写交付时，沿用写侧对同一已核验交付的唯一应用反查。
    if (current["judgment"] == "applicable" and not current["application_id"]
            and current["delivery_event_id"] and current["delivery_event_id"] == core["delivery_event_id"]
            and len(delivery_apps) == 1):
        current["application_id"] = delivery_apps[0]["application_id"]
    if not latest.get("hit_event_id") and not latest.get("task_id"):
        # 不把当前路由后来才派生的任务或本次新证据倒填给旧回执。
        task = core["hit_task_id"] or next(iter(established), None)
        if not task and core["hit_route_id"]:
            order, _ = _route_evidence(conn, core["hit_route_id"])
            task = _derived_at(order, latest["sequence"])
        if task is not _MANY_TASKS:
            current["task_id"] = task
    return _judgment_content(current)


def _replays_rejected(entries, item, disposition_id):
    """调用者已限定命中事件。新旧摘要字段不同，核对内容也须比对，revises 不参与。"""
    return any(entry["disposition_id"] == disposition_id or
               _judgment_content(entry) == _judgment_content(item) for entry in entries)


def _classify(hit_rows, dispositions):
    """按链序逐条判断。读取、写入、重试、改判都只继承先前已通过归属检查的历史。"""
    grouped = {row["event_id"]: [] for row in hit_rows}
    unattributable = []
    established = {}
    rejected = set()
    rejected_by_hit = {}

    def diagnose(item, attribution, matches, diagnostic=None):
        # 只信本次分类找到的命中。任何唯一定位后的拒绝都必须参与该命中的重放检查，
        # 包括父回执被隔离的各级改判。零解、多解不把限制扩散到同名命中。
        rejected_hit = matches[0]["event_id"] if len(matches) == 1 else None
        rejected.add(item["disposition_id"])
        if rejected_hit is not None:
            rejected_by_hit.setdefault(rejected_hit, []).append(item)
        unattributable.append(dict(item, match_count=len(matches) if attribution == "ambiguous" else 0,
                                   attribution=attribution, diagnostic=diagnostic, rejected_hit=rejected_hit))

    for item in sorted(dispositions, key=lambda entry: entry.get("sequence") or 0):
        sequence = item.get("sequence")
        available = [row for row in hit_rows
                     if sequence is not None and row["sequence"] <= sequence]
        anchor = item.get("hit_event_id")
        quality = "proven"
        if isinstance(anchor, str) and anchor:
            matched = [row for row in available if row["event_id"] == anchor]
            if not matched:
                diagnose(item, "unknown-hit-event", matched)
                continue
        else:
            matched = list(_legacy_candidates(available, item, sequence, established))
            recorded = item.get("recorded_at")
            # 不用壁钟排除多解中的一条。任一可能归属与时钟矛盾就保留诊断。
            if recorded is not None and any(row["created_at"] > recorded for row in matched):
                diagnose(item, "unrecoverable-ordering", matched)
                continue
            if _disposition_binding(item) == (None, None) and not _evidence_binding(item)[0]:
                quality = "inferred"
        if len(matched) != 1:
            diagnose(item, "ambiguous" if matched else "unproven", matched)
            continue
        row = matched[0]
        history = grouped[row["event_id"]]
        parent = item.get("revises")
        if (isinstance(parent, str) and parent in rejected and not _direct_evidence(row, item)
                and not any(entry["disposition_id"] == parent for entry in history)):
            diagnose(item, "unproven", matched, diagnostic="revision refers to an unproven judgment")
            continue
        # 旧入口可能已经把去掉父 ID 的副本写进链里。与写侧一样，只比较本命中的记录。
        if (_replays_rejected(rejected_by_hit.get(row["event_id"], ()), item, item["disposition_id"])
                and not _direct_evidence(row, item)):
            diagnose(item, "unproven", matched, diagnostic="replay of an unproven judgment")
            continue
        if not _binding_proven(row, item, established):
            diagnose(item, "unproven", matched,
                     diagnostic="请核对该回执之前的 task.submitted 和直答证据，"
                                "归属未证实，不能据此改判。请按当前有效命中重新核对。")
            continue
        if item.get("task_id"):
            established[row["event_id"]] = item["task_id"]
        history.append(dict(item, attribution_quality=quality))
    return grouped, unattributable


def _hit_history(conn, hit_id, hit_event_id):
    """该命中自己的结论链，以及同一 hit_id 上的歧义/弱归属旧结论。

    返回本命中历史、全组诊断、其他命中的弱归属记录。全组诊断用于核验改判引用，
    写入端按 rejected_hit 区分本命中、其他命中和无法定位的旧记录。
    """
    records, _ = _records(conn, DISPOSITION, _validate_disposition_payload)
    items = [dict(row["value"], event_id=row["event_id"], recorded_at=row["created_at"],
                  sequence=int(row["sequence"]))
             for row in records if row["value"].get("hit_id") == hit_id]
    grouped, unattributable = _classify(_hit_rows_for(conn, hit_id), items)
    weak = [item for key, values in grouped.items() if key != hit_event_id
            for item in values if item.get("attribution_quality") == "inferred"]
    return grouped.get(hit_event_id, []), unattributable, weak


def _all_applications(conn):
    """全部应用记录：一次交付可能同时接受多张候选的应用，核验不能只看本候选。"""
    from .experience_loop import _events
    return _events(conn, "memory.application_recorded")


def _delivery(conn, event_id):
    from .delivery_events import rows
    valid, _ = rows(conn, ("task.delivery_recorded",), lambda _kind, value: None)
    return next((dict(row) for row in valid if row["event_id"] == event_id), None)


def _bound_task(conn, task_id):
    """核对来源必须是真实日常任务；审计／审查／验证壳一律拒绝。"""
    if not task_id:
        return None
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        return None  # 宿主直办任务没有本地任务行：由证据绑定校验兜底。
    from .workflow import is_ordinary_user_task, verified_snapshot
    task = dict(row)
    snapshot = verified_snapshot(task)
    if not is_ordinary_user_task(task, snapshot, conn):
        raise ValueError("核对结论只能绑定真实日常任务；审计、审查、验证壳和发布验收不作为核对来源")
    return task


def record_disposition(store, value):
    """执行者登记对某次命中的适用／不适用／待核对结论，并绑定该命中任务上的验证或交付证据。"""
    from .experience_loop import _chain, _safe, _text
    if not isinstance(value, dict):
        raise ValueError("disposition must be a JSON object")
    _safe(value)
    allowed = {"version", "hit_id", "candidate_id", "judgment", "checked_by", "reason",
               "missing_conditions", "verification_task_id", "application_id",
               "delivery_event_id", "revises", "task_id", "route_id"}
    unknown = set(value) - allowed
    if unknown:
        raise ValueError("unknown disposition fields: " + ",".join(sorted(unknown)))
    if value.get("version") != 1:
        raise ValueError("disposition requires version=1")
    judgment = value.get("judgment")
    if judgment not in JUDGMENTS:
        raise ValueError("judgment must be applicable, not_applicable or pending")
    hit_id = _clean_ref(value.get("hit_id"), "hit_id")
    candidate_id = _clean_ref(value.get("candidate_id"), "candidate_id")
    checked_by = _clean_ref(value.get("checked_by"), "checked_by", 128)
    reason = _text(value.get("reason"), "reason")[:4000]
    missing = _text_list(value.get("missing_conditions"), limit=240)
    verification_task_id = _optional_ref(value.get("verification_task_id"), "verification_task_id")
    application_id = _optional_ref(value.get("application_id"), "application_id")
    delivery_event_id = _optional_ref(value.get("delivery_event_id"), "delivery_event_id")
    revises = _optional_ref(value.get("revises"), "revises")
    task_id = _optional_ref(value.get("task_id"), "task_id")
    route_id = _optional_ref(value.get("route_id"), "route_id")
    if judgment == "applicable" and not (application_id or delivery_event_id):
        raise ValueError("适用结论必须绑定既有 memory-application-record 应用记录或已验收交付事件")
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        chain = _chain(conn)
        # 0) 回执声明的任务先过同一条普通任务判定：审计、审查、验证壳和发布验收直接拒，
        #    不因命中查询顺序不同而换成语义模糊的“找不到命中”。
        _bound_task(conn, task_id)
        # 1) 用全部显式选择器唯一定位命中；选择器冲突或多解都在这里原子拒绝，不落任何事件。
        hit = _find_hit(conn, hit_id, candidate_id, route_id, task_id)
        if not hit:
            if route_id or task_id:
                raise ValueError("unknown hit for this route or task; 命中不属于该绑定")
            raise ValueError("unknown hit; 先经日常路由／提交登记该命中再写核对结论")
        hit_route, hit_task = _hit_binding(hit["value"])
        # 2) 命中实际绑定的任务：显式任务优先，纯路由命中按该路由唯一派生的任务。
        #    这是结论、改判与证据的唯一分域；不再允许“命中属于 A、证据来自 B”。
        # 该命中此前的结论链（含改判）一旦确立了真实任务，后续改判、重试和「没有新证据」
        # 的更新都必须保持这个归属；换任务的改判在这里被拒（同一事务、原子不写）。
        history, unattributed, weak_elsewhere = _hit_history(conn, hit_id, hit["event_id"])
        established = {item.get("task_id") for item in history if item.get("task_id")}
        if len(established) > 1:
            raise ValueError("legacy judgments of this hit disagree on the task; "
                             "resolve that history before writing a new one")
        # 归属优先级：命中自带绑定 → 历史已确立的任务 → 该路由唯一派生的任务。
        # 只有前两者都拿不出归属时才去看路由派生；多解时须改用任务型命中，
        # 已经锁定归属的命中不得因为该路由后来又派生出别的任务而被拒（读写同一优先级）。
        domain = hit_task or (next(iter(established)) if established else None)
        derived = None if domain else _route_task(conn, hit_route)
        if derived is _MANY_TASKS:
            raise ValueError("hit route maps to several tasks; 请另行登记或选用只带 task_id、"
                             "不带 route_id 的任务型命中，再仅按 task_id 写入结论")
        if derived is not _UNSUBMITTED_ONLY:
            domain = domain or derived
        claims = {item for item in (domain, task_id) if item} | established
        # 3) 先解析、再核验：显式应用与按交付反查共用同一段检查。
        #    mine   = 本候选在该交付该任务上的应用（applicable 的唯一反查集合）
        #    linked = 该交付 application_ids 列出的全部同任务应用（可能含其他候选）
        #    解析不到的引用、跨任务引用、重复引用都直接拒绝，不静默遗漏。
        delivery_value = None
        if delivery_event_id:
            found = _delivery(conn, delivery_event_id)
            if not found or found["value"].get("decision") != "accept":
                raise ValueError("delivery evidence must be an accepted task.delivery_recorded event")
            delivery_value = found["value"]
        if delivery_value is not None:
            # 交付自身必须能独立定位到任务，并与命中／回执／应用任务一致：与它列了几个
            # 应用、以及本次判断是适用还是待核对／不适用无关。零应用的交付不能跨任务引用。
            delivery_task = delivery_value.get("real_task_id")
            if not isinstance(delivery_task, str) or not delivery_task.strip():
                raise ValueError("delivery evidence needs its own real_task_id to be citable")
            claims.add(delivery_task)
        known = {item["application_id"]: item for item in _all_applications(conn)}
        referenced = list(delivery_value.get("application_ids") or []) if delivery_value else []
        if len(set(referenced)) != len(referenced):
            raise ValueError("delivery lists duplicate application ids")
        linked = []
        for identifier in referenced:
            item = known.get(identifier)
            if item is None:
                raise ValueError("delivery references an application record we cannot resolve")
            if item["real_task"]["id"] != delivery_value.get("real_task_id"):
                raise ValueError("delivery references an application from another task")
            linked.append(item)
        mine = [item for item in linked if item.get("candidate_id") == candidate_id]
        application = None
        if application_id:
            application = known.get(application_id)
            if not application or application.get("candidate_id") != candidate_id:
                raise ValueError("application record does not belong to this candidate")
            if delivery_value is not None and application not in linked:
                raise ValueError("delivery did not accept the bound application")
        elif delivery_value is not None and judgment == "applicable":
            if len(mine) != 1:
                raise ValueError("适用结论必须绑定该任务上该候选的实际应用记录（唯一）")
            application = mine[0]
        from .experience_loop import _application_files
        targets = {item["application_id"]: item for item in linked}
        if application is not None:
            targets[application["application_id"]] = application
        for item in targets.values():
            claims.add(item["real_task"]["id"])
            _application_files(item)  # 成品与独立执行证据文件指纹，交付接受的其他候选应用同样核验
            if delivery_value is not None and delivery_value.get("artifact") != item["artifact"]:
                raise ValueError("delivery product version differs from the bound application")
        if application is not None:
            application_id = application["application_id"]
        if len(claims) > 1:
            raise ValueError("处置证据与命中实际绑定的任务不一致: " + ",".join(sorted(claims)))
        # 空归属保护与重放共用本命中的隔离记录。无法定位的诊断和别处的弱归属
        # 仍禁止猜绑。唯一指向别处的诊断仅参与全组的改判引用检查和计数。
        isolated = [entry for entry in unattributed if entry.get("rejected_hit") == hit["event_id"]]
        unresolved = any(entry.get("rejected_hit") is None for entry in unattributed)
        if not domain and (isolated or unresolved or weak_elsewhere):
            raise ValueError(
                "legacy judgment history cannot be attributed to this hit; "
                "refusing to rebind from an empty attribution")
        real_task_id = claims.pop() if claims else None
        _bound_task(conn, real_task_id)  # 统一普通任务判定；审计／审查／验证壳和发布验收一律拒绝
        if judgment == "not_applicable" and application_id:
            raise ValueError("不适用结论不能同时声明实际应用记录")
        if verification_task_id:
            task_row = conn.execute("SELECT * FROM tasks WHERE id=?", (verification_task_id,)).fetchone()
            from .workflow import verified_snapshot
            trial = verified_snapshot(dict(task_row)).get("experience_trial") if task_row else None
            if not isinstance(trial, dict) or trial.get("source_task_id") != candidate_id:
                raise ValueError("verification task is not an isolated trial of this candidate")
            binding = (trial.get("card") or {}).get("experience_application")
            if isinstance(binding, dict) and binding.get("real_task_id") and real_task_id \
                    and binding["real_task_id"] != real_task_id:
                raise ValueError("verification task validates another task's application")
        core = {"version": 1, "hit_id": hit_id, "candidate_id": candidate_id,
                "candidate_sha256": hit["value"].get("candidate_sha256"),
                # 命中事件的不可变身份：新写入必须能按它原样读回、改判与幂等重放，
                # 不再依赖可能与旧数据撞形的 (route, task) 绑定列。
                "hit_event_id": hit["event_id"],
                "hit_route_id": hit_route, "hit_task_id": hit_task, "task_id": real_task_id,
                "judgment": judgment, "checked_by": checked_by, "reason": reason,
                "missing_conditions": missing, "verification_task_id": verification_task_id,
                "application_id": application_id, "delivery_event_id": delivery_event_id}
        from .experience_workflow import digest
        disposition_id = digest(core)
        latest = history[-1] if history else None
        # 旧载荷与新 core 的摘要字段不同。只比较本命中的现行事件，不搜索更早的相同正文。
        if latest is not None:
            same_body = _current_content(conn, latest, core, established, mine) == _judgment_content(core)
            if latest["disposition_id"] == disposition_id and not same_body:
                raise ValueError("same disposition_id has different judgment content")
            if same_body:
                parent = _optional_ref(latest.get("revises"), "revises")
                if revises == latest["disposition_id"] or revises != parent:
                    raise ValueError("revises does not name the original parent; retry with the original receipt")
                return dict(latest, hit_id=hit_id, idempotent=True,
                            judgment_label=JUDGMENTS[latest["judgment"]],
                            event_id=latest["event_id"], event_chain_head=chain["head"])
        if (revises and any(entry["disposition_id"] == revises for entry in unattributed)
                and not any(entry["disposition_id"] == revises for entry in history)):
            raise ValueError("revises does not name a current judgment for this hit")
        if _replays_rejected(isolated, core, disposition_id):
            raise ValueError("unproven judgment cannot be replayed; submit a fresh judgment")
        # 后到的异常导入不应破坏原样重放。没有已确立任务时，禁止借新证据补绑。
        if derived is _UNSUBMITTED_ONLY:
            raise ValueError("该路由只有缺少 task.submitted 的任务行，无法确认任务归属，拒绝写入结论")
        if latest and revises != latest.get("disposition_id"):
            raise ValueError("this hit already has a newer judgment; reread it and resubmit with revises")
        if not latest and revises:
            raise ValueError("revises does not name a current judgment for this hit")
        row = dict(core, disposition_id=disposition_id, route_id=hit_route, revises=revises,
                   counts_as_formal_reuse=False, normal_retrieval=False)
        # 仅存储同一写事务查到的事实，不接受调用方声明。随事件入链，不改变请求幂等摘要。
        if hit_route and not hit_task and real_task_id and _route_task(conn, hit_route) is None:
            row["route_tasks_absent"] = True
        _safe(row)
        event_id = store._append_event_tx(conn, candidate_id, DISPOSITION, row)
    return dict(row, event_id=event_id, event_chain_head=chain["head"],
                judgment_label=JUDGMENTS[judgment], idempotent=False,
                legacy_history_unattributed=len(unattributed))


def _candidate_view(conn, candidate_id, cache):
    if candidate_id in cache:
        return cache[candidate_id]
    from .reuse_scores import is_formal
    row = conn.execute("SELECT * FROM memory_candidates WHERE task_id=?", (candidate_id,)).fetchone()
    candidate = dict(row) if row else {}
    source = conn.execute("SELECT prompt,status FROM tasks WHERE id=?", (candidate_id,)).fetchone()
    view = {"candidate_id": candidate_id,
            "candidate_sha256": candidate.get("evidence_sha256"),
            "candidate_status": candidate.get("status") or "unknown",
            "title": (source["prompt"] if source else None),
            "source_task_status": source["status"] if source else None,
            "formal": is_formal(candidate)}
    cache[candidate_id] = view
    return view


def _frozen_hits(conn, task_id):
    """旧数据：提交时冻结了建议却没有命中账，仍按快照读出候选与命中原因。

    只回推通过普通任务判定的历史任务；审计、审查、验证壳和发布验收任务的快照
    不得充当日常命中来源（审查隔离）。
    """
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        return [], None
    try:
        from .workflow import verified_snapshot
        snapshot = verified_snapshot(dict(row))
    except (ValueError, KeyError, TypeError):
        return [], "frozen snapshot is not verifiable"
    try:
        if _is_review_task(conn, task_id):
            return [], "frozen snapshot belongs to a review/audit task, not a daily hit"
    except ValueError as exc:
        return [], str(exc)
    suggestions = snapshot.get("trial_suggestions") or []
    result = []
    for item in suggestions:
        if not isinstance(item, dict) or not (item.get("candidate_id") or item.get("task_id")):
            continue
        result.append({
            "version": 1, "hit_id": hit_identity(item),
            "candidate_id": item.get("candidate_id") or item.get("task_id"),
            "candidate_sha256": item.get("candidate_sha256"),
            "delivery_review_id": item.get("delivery_review_id"),
            "problem_key": item.get("problem_key") or "",
            "match_basis": item.get("match_basis"),
            "match_reason": item.get("match_reason") or "",
            "matched_keywords": list(item.get("matched_keywords") or [])[:32],
            "negated_keywords": list(item.get("negated_keywords") or [])[:8],
            "missing_conditions": list(item.get("missing_conditions") or [])[:8],
            "hit_source": "frozen_snapshot", "route_id": None, "task_id": task_id,
            "normal_retrieval": False, "counts_as_formal_reuse": False})
    return result, None


def _trials(conn, candidate_id, cache):
    """候选 -> 已发起的隔离验证任务；只读展示，不作为资格判定。"""
    if candidate_id in cache:
        return cache[candidate_id]
    result = []
    from .workflow import verified_snapshot
    for row in conn.execute(
        "SELECT * FROM tasks WHERE json_extract(execution_snapshot_json,"
        "'$.experience_trial.source_task_id')=? ORDER BY created_at", (candidate_id,)):
        task = dict(row)
        try:
            trial = verified_snapshot(task).get("experience_trial")
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(trial, dict) and trial.get("source_task_id") == candidate_id:
            result.append({"task_id": task["id"], "status": task["status"], "kind": "isolated_validation",
                           "attempt_id": trial.get("attempt_id"), "card_sha256": trial.get("card_sha256")})
    cache[candidate_id] = result
    return result


def _hit_view(entry):
    return {key: entry.get(key) for key in
            ("hit_id", "match_basis", "match_reason", "matched_keywords", "negated_keywords",
             "problem_key", "missing_conditions", "delivery_review_id")}


def _history_view(history):
    return [{"judgment": item["judgment"], "judgment_label": JUDGMENTS[item["judgment"]],
             "reason": item.get("reason"), "checked_by": item.get("checked_by"),
             "recorded_at": item.get("recorded_at"), "disposition_id": item["disposition_id"],
             "revises": item.get("revises"), "task_id": item.get("task_id")} for item in history]


def _item(conn, entry, history, applications, deliveries, trial_cache, views, reuse):
    latest = history[-1] if history else None
    view = _candidate_view(conn, entry["candidate_id"], views)
    application = next((item for item in applications
                        if latest and item.get("application_id") == latest.get("application_id")), None)
    delivery = next((item for item in deliveries
                     if latest and item.get("event_id") == latest.get("delivery_event_id")), None)
    withdrawn = bool(delivery and any(
        other["value"].get("decision") == "withdraw"
        and other["value"].get("withdraws_delivery_event_id") == delivery["event_id"]
        for other in deliveries))
    drift = bool(entry.get("candidate_sha256") and view.get("candidate_sha256")
                 and entry["candidate_sha256"] != view["candidate_sha256"])
    verification_task_id = latest.get("verification_task_id") if latest else None
    return {
        "candidate_id": entry["candidate_id"],
        "candidate_sha256": entry.get("candidate_sha256") or view.get("candidate_sha256"),
        "candidate_version_drift": drift,
        "title": view.get("title"),
        "candidate_status": view.get("candidate_status"),
        "formal": bool(view.get("formal")),
        "hit": _hit_view(entry),
        "hit_source": entry.get("hit_source", "ledger"),
        # hit_binding 只反映命中事件自己的绑定；归属解析结果放在 task_id 与 bound_task_id。
        "hit_binding": {"route_id": entry.get("route_id"), "task_id": entry.get("task_id")},
        "bound_task_id": entry.get("bound_task_id") or entry.get("task_id"),
        "route_id": entry.get("route_id"),
        # 结论把命中绑到真实回执任务时，回读按结论的任务显示。
        "task_id": ((latest.get("task_id") if latest else None)
                    or entry.get("bound_task_id") or entry.get("task_id")),
        "judgment": latest["judgment"] if latest else None,
        "judgment_label": JUDGMENTS[latest["judgment"]] if latest else UNJUDGED,
        "judgment_source": "advice_record" if latest else None,
        "reason": latest.get("reason") if latest else None,
        "checked_by": latest.get("checked_by") if latest else None,
        "recorded_at": latest.get("recorded_at") if latest else entry.get("recorded_at"),
        "history": _history_view(history),
        "evidence": {
            "application": ({key: application.get(key) for key in
                             ("application_id", "application_location", "artifact", "execution_evidence",
                              "real_task", "formal_reuse")} if application else None),
            "delivery": ({"event_id": delivery["event_id"], "decision": delivery["value"].get("decision"),
                          "accepted": not withdrawn,
                          "artifact": delivery["value"].get("artifact"),
                          "delivery_record": delivery["value"].get("delivery_record")} if delivery else None),
            "verification_tasks": [dict(row, referenced=bool(
                verification_task_id and row["task_id"] == verification_task_id))
                for row in _trials(conn, entry["candidate_id"], trial_cache)],
        },
        "verification_task_id": verification_task_id,
        "formal_reuse_score_readonly": int((reuse.get(entry["candidate_id"]) or {}).get("formal_reuse_score", 0)),
        "normal_retrieval": False,
        "counts_as_formal_reuse": False,
    }


def read_dispositions_tx(conn, *, candidate_id=None, task_id=None, route_id=None, day=None, limit=_LIMIT):
    """只读回读（复用调用方已有只读连接）：候选 ID、命中原因、结论与证据。"""
    from .experience_loop import _chain, _event_payload
    from .workday_ledger import day_of
    for name, value in (("candidate_id", candidate_id), ("task_id", task_id), ("route_id", route_id)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError("invalid " + name)
    if day is not None:
        from datetime import date as _date
        try:
            _date.fromisoformat(day)
        except (TypeError, ValueError):
            raise ValueError("day must be YYYY-MM-DD")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError("limit must be 1..1000")
    chain = _chain(conn)
    hits, problems = _records(conn, HIT, _validate_hit_payload)
    judgments, more = _records(conn, DISPOSITION, _validate_disposition_payload)
    applications, app_problems = _records(conn, "memory.application_recorded", _event_payload)
    deliveries, delivery_problems = _records(conn, "task.delivery_recorded", _event_payload)
    problems = problems + more + app_problems + delivery_problems
    application_values = [row["value"] for row in applications]
    from .reuse_scores import projection_tx
    reuse = projection_tx(conn)
    dispositions_by_hit = {}
    for row in judgments:
        dispositions_by_hit.setdefault(row["value"].get("hit_id"), []).append(
            dict(row["value"], event_id=row["event_id"], recorded_at=row["created_at"],
                 sequence=int(row["sequence"])))
    views, trial_cache, entries, seen = {}, {}, [], set()
    hits_by_id = {}
    for row in hits:
        hits_by_id.setdefault(row["value"]["hit_id"], []).append(row)
    # 以结论驱动分类，孤立事件也只诊断一次。只有成功归属的历史能遮掉旧应用。
    history_cache, judged_apps = {}, set()
    for hit_id, dispositions in dispositions_by_hit.items():
        rows = _hit_rows_for(conn, hit_id, hits_by_id.get(hit_id, ()))
        grouped, unattributed = _classify(rows, dispositions)
        history_cache[hit_id] = grouped
        judged_apps.update(item["application_id"] for history in grouped.values()
                           for item in history if item.get("application_id"))
        for item in unattributed:
            problems.append({"event_id": item["event_id"], "hit_id": hit_id,
                             "reason": item.get("diagnostic") or
                                       "legacy judgment cannot be attributed to this hit; "
                                       "kept as history, rebinding refused",
                             "match_count": item["match_count"], "attribution": item["attribution"]})

    def history_for(hit_event_id, hit_id):
        """按命中事件的不可变身份取历史；与写侧 `_hit_history` 同一入口。"""
        return history_cache.get(hit_id, {}).get(hit_event_id, [])

    def attributed_task(hit_event_id, hit_id):
        """该命中已确立的任务归属：只有一致的一条时用它，否则回落到路由派生。"""
        tasks = {item.get("task_id") for item in history_for(hit_event_id, hit_id)
                 if item.get("task_id")}
        return next(iter(tasks)) if len(tasks) == 1 else None

    for row in hits:
        value = row["value"]
        hit_history = history_for(row["event_id"], value["hit_id"])
        # 归属优先级与写侧一致：命中自带绑定 → 历史已确立任务 → 该路由唯一派生任务。
        derived = _route_task(conn, value.get("route_id"))
        domain = (value.get("task_id")
                  or attributed_task(row["event_id"], value["hit_id"])
                  or (None if derived in (_MANY_TASKS, _UNSUBMITTED_ONLY) else derived))
        bound = [item.get("task_id") for item in hit_history]
        if candidate_id and value["candidate_id"] != candidate_id:
            continue
        if route_id and value.get("route_id") != route_id:
            continue
        if task_id and task_id not in [value.get("task_id"), domain] + bound:
            continue
        seen.add((value.get("route_id"), domain, value["hit_id"]))
        entries.append(dict(value, hit_source="ledger", recorded_at=row["created_at"],
                            bound_task_id=domain, event_id=row["event_id"]))
    # 旧数据：本账没有事件的冻结快照命中，照样读回候选 ID 与命中原因。
    frozen_tasks = [task_id] if task_id else []
    if candidate_id and not frozen_tasks:
        frozen_tasks = [item["value"].get("task_id") for item in hits
                        if item["value"]["candidate_id"] == candidate_id]
    for frozen_task in dict.fromkeys(item for item in frozen_tasks if item):
        frozen_rows, skip_reason = _frozen_hits(conn, frozen_task)
        if skip_reason:
            problems.append({"event_id": None, "task_id": frozen_task, "reason": skip_reason})
        for item in frozen_rows:
            if route_id or (item["route_id"], item["task_id"], item["hit_id"]) in seen:
                continue
            if candidate_id and item["candidate_id"] != candidate_id:
                continue
            seen.add((item["route_id"], item["task_id"], item["hit_id"]))
            entries.append(dict(item, recorded_at=None, bound_task_id=item["task_id"],
                                event_id=None))
    items = [_item(conn, entry, history_for(entry["event_id"], entry["hit_id"]),
                   application_values, deliveries, trial_cache, views, reuse) for entry in entries]
    # 旧数据：只有历史应用记录、没有本账结论的，按“适用（历史应用记录）”读出。
    for application in application_values:
        if route_id or application["application_id"] in judged_apps:
            continue
        if candidate_id and application["candidate_id"] != candidate_id:
            continue
        if task_id and application["real_task"]["id"] != task_id:
            continue
        view = _candidate_view(conn, application["candidate_id"], views)
        items.append({
            "candidate_id": application["candidate_id"],
            "candidate_sha256": application.get("candidate_sha256") or view.get("candidate_sha256"),
            "candidate_version_drift": False,
            "title": view.get("title"), "candidate_status": view.get("candidate_status"),
            "formal": bool(view.get("formal")),
            "hit": {"hit_id": None, "match_basis": None, "match_reason": None,
                    "matched_keywords": [], "negated_keywords": [], "problem_key": None,
                    "missing_conditions": [],
                    "delivery_review_id": application.get("delivery_review_id")},
            "hit_source": "legacy_application",
            "hit_binding": {"route_id": None, "task_id": application["real_task"]["id"]},
            "route_id": None, "task_id": application["real_task"]["id"],
            "judgment": "applicable", "judgment_label": JUDGMENTS["applicable"],
            "judgment_source": "legacy_application",
            "reason": application.get("steps_applied"), "checked_by": None,
            "recorded_at": None, "history": [],
            "evidence": {
                "application": {key: application.get(key) for key in
                                ("application_id", "application_location", "artifact",
                                 "execution_evidence", "real_task", "formal_reuse")},
                "delivery": None,
                "verification_tasks": [dict(row, referenced=False)
                                       for row in _trials(conn, application["candidate_id"], trial_cache)]},
            "verification_task_id": None,
            "formal_reuse_score_readonly": int((reuse.get(application["candidate_id"]) or {}).get("formal_reuse_score", 0)),
            "normal_retrieval": False,
            "counts_as_formal_reuse": False,
        })
    if day is not None:
        items = [item for item in items
                 if item.get("recorded_at") is not None and day_of(item["recorded_at"]) == day]
    items.sort(key=lambda item: (item.get("recorded_at") or 0, item["candidate_id"],
                                 str(item["hit"].get("hit_id"))))
    items = items[-limit:]
    summary = {"hits": len(items),
               "judged": sum(1 for item in items if item["judgment"]),
               "applicable": sum(1 for item in items if item["judgment"] == "applicable"),
               "not_applicable": sum(1 for item in items if item["judgment"] == "not_applicable"),
               "pending": sum(1 for item in items if item["judgment"] == "pending"),
               "unjudged": sum(1 for item in items if not item["judgment"]),
               "normal_retrieval": False,
               "counts_as_formal_reuse": False,
               "formal_reuse_metric": "memory.reuse_scored 投影，只读；建议账不写分"}
    payload = {"ok": True, "version": 1, "source": "events", "event_chain_head": chain["head"],
               "filters": {"candidate_id": candidate_id, "task_id": task_id,
                           "route_id": route_id, "day": day, "limit": limit},
               "summary": summary, "items": items, "problems": problems}
    from .experience_workflow import digest
    return dict(payload, ledger_sha256=digest(payload))


def read_dispositions(store, **filters):
    """只读回读：自己开只读连接，语义与 read_dispositions_tx 相同。"""
    with store.read_only() as conn:
        return read_dispositions_tx(conn, **filters)
