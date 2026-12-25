# v1.6.38 KnowLP 轨迹检索修订号热修候选

前驱为 v1.6.37。本版为精准热修，修复上线真实入口回验发现的 KnowLP 被动轨迹日志检索降级问题，并收口 v1.6.37 独立审查的两项轻量整理建议；数据库结构保持 7 不变，既有四个部署步骤不变，20 个受管监看界面文件零变动。独立审查及生产切换尚未进行。

## 改动内容

1. **修复 `memory-retrieve` 索引修订号假漂移（P1）**：
   - 在 `src/xiaoba_agentos/memory.py` 抽取共享常量 `_KNOWLP_RUNTIME_LOGS = frozenset({"trajectory.jsonl", "feedback_log.jsonl"})`；
   - `index_sha256()` 与 `_index_revision()` 共用该常量排除 KnowLP 运行时追加的轨迹与反馈日志，彻底消除检索期间写入 `trajectory.jsonl` 触发的「KnowLP 索引在检索期间发生变化，请重试」降级，同时保持静态图谱文件（`meta_index.json`、`dual_graph.json` 等）并发修改拦截严格生效。
2. **收口 v1.6.37 双审轻量整理建议**：
   - 统一 `src/xiaoba_agentos/memory.py:_query_command()` 与 `scripts/knowlp_query.py` 的 `--caller` 截断上限为 32 字符，与监看中心 `overview.py:_extract_knowlp_caller()` 保持同一口径；
   - 将 `tests/test_deployment_predecessor_binding.py` 中仍带 `v1635` 前缀的历史测试方法名更名为 `test_candidate_cannot_reuse_older_declaration_or_skip_any_predecessor`。

## 验收范围

- 对照清单确认 20 个受管界面文件全部衔接冻结前驱 `v1.6.37`，变化文件数为 0；数据库结构 7 和既有四个部署步骤不变。
- 验证模拟 KnowLP 在检索期间向 `trajectory.jsonl` 追加轨迹行时 `MemoryBridge.retrieve_with_receipt()` 返回 `canonical_match` 并给出真实命中，同时静态图谱文件在检索期间被篡改仍返回 `degraded` 拦截。
- 新增回归测试：`tests/test_v1638_knowlp_revision.py`、`tests/test_v1638_release.py` ← 2026-12-21。
- 测试与独立审查回执应各自绑定对应源码清单指纹。
