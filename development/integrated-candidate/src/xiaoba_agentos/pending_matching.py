"""Bounded, explainable lexical recall. No model calls, writes or adoption."""
import re
import unicodedata

LIMIT = 5
_NOISE = {"方法", "经验", "任务", "进行", "处理", "问题", "用户", "可以", "使用", "一个", "需要", "怎么", "如何", "完成", "流程", "检查", "请帮", "帮我", "现在"}
_ALIASES = {"颜色调整": "调色", "色彩调整": "调色", "抠像": "抠图", "移除背景": "抠图", "字幕条": "字幕", "命令行": "cli", "工作目录": "工作区"}
# 只收“用户不想要”这类偏好否定；去掉/移除/去除是操作动词（如“移除背景”＝抠图），不算否定。
_NEGATION_CUES = ("不需要", "不用", "不要", "无需", "不加", "不含", "不带", "别加", "别用",
                  "别做", "勿", "拒绝", "避免", "排除")
_CLAUSES = re.compile(r"[，,、；;。！!？?\n\r\t ]+")


def normalize(text):
    value = unicodedata.normalize("NFKC", str(text or "")).casefold()[:8000]
    for source, target in _ALIASES.items():
        value = value.replace(source, target)
    return value


def terms(text):
    value = normalize(text)
    result = set(re.findall(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", value))
    for run in re.findall(r"[\u3400-\u9fff]+", value):
        result.update(run[i:i + 2] for i in range(len(run) - 1))
    return {item for item in result if item not in _NOISE and len(item) >= 2}


def negated_terms(text):
    """查询里被明确否定的词面：只在同一小句内、否定线索之后生效。

    “字幕不要太大”否定的是“太大”，“不要字幕，只要装饰”否定的是“字幕”。
    同一句里另有正面陈述的词面（“字幕位置要准，不要字幕动画”里的“字幕”）不算否定；
    否定只削弱证据，不新增否决词。
    """
    positive, negative = set(), set()
    for clause in _CLAUSES.split(normalize(text)):
        found = [(clause.find(cue), cue) for cue in _NEGATION_CUES if cue in clause]
        if not found:
            positive |= terms(clause)
            continue
        index, cue = min(found)
        positive |= terms(clause[:index])
        negative |= terms(clause[index + len(cue):])
    return negative - positive


def explain(problem_key, query, title, policy):
    exact = bool(problem_key and problem_key.strip() == policy.get("problem_key"))
    metadata = " ".join(str(policy.get(k) or "") for k in ("task_type", "applicability_conditions", "environment"))
    source = normalize(title + " " + metadata)
    needle = normalize(query).strip()
    overlap = terms(needle) & terms(source)
    rejected = sorted(overlap & negated_terms(needle))
    dropped = set(rejected)
    matched = sorted(overlap - dropped)
    substring = bool(needle and len(needle) >= 2 and needle in source)
    strong = any(re.search(r"[a-z0-9]", term) and len(term) >= 3 for term in matched)
    # A single shared Chinese bigram is too broad for full-sentence recall.
    # 被明确否定的重合不计入证据；整句照抄遇到否定时也降级为需核对。
    lexical = (substring and not rejected) or strong or len(matched) >= 2
    if (problem_key or needle) and not (exact or lexical):
        return None
    return {"match_basis": "problem_key" if exact else "keywords" if lexical else "inventory",
            "matched_keywords": matched, "negated_keywords": rejected,
            "match_score": 1000 if exact else 100 + len(matched) if substring and not rejected else len(matched),
            "match_reason": "problem_key精确匹配" if exact
            else "关键词重合，适用条件仍需核实" if lexical and not rejected
            else "关键词重合，已排除明确否定项，适用条件仍需核实" if lexical
            else "待验证库存"}
