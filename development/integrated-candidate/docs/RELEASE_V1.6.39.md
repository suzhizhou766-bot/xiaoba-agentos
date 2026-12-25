# v1.6.39 受管技能审查架构升级与裁决中心只读优化候选

前驱为 v1.6.38。本版落盘两项经确认的升级：一是面向受管技能审查的四处核心架构接线，二是裁决中心「Agent 池 · 独立审查材料」只读展示层的筛选、折叠与节点可读名升级；数据库结构保持 7 不变，既有四个部署步骤不变，20 个受管监看界面文件零变动。独立审查及生产切换尚未进行。

## 改动内容

1. **受管技能审查四处核心架构升级（适用范围仅限受管技能审查，日常直办、普通任务与经验评分保持原路径）**：
   - **结构化回执直通（`adapters.py`、`store_tasks.py`、`skill_review_gate.py`）**：`PoolCliAdapter.run()` 在合并页眉与正文前提取结构化回执元信息 `receipt_meta`（页眉结论、正文 SHA-256、证据引用与工作日志锚点）并写入 `agent.finished` 事件，保持 `schema 7` 不新增表。
   - **单一判票源与结算前门检（`skill_review_gate.py`、`cli.py`、`orchestrator.py`、`task_scores.py`、`content_index.py`）**：官方技能审查提交时写入结构化 `skill_review_contract`；Worker 结算前、任务计分与技能发布检查统一调用 `evaluate_skill_receipt()`，缺标、重复标记、非末行标记、页眉与正文结论冲突及 `NEEDS_INFO` 统一暂停补问题席且不计分，有效 `FAIL` 保留审查贡献分并在结算文本显式标明禁止放行。
   - **结算与计分绑定选定运行号（`experience_workflow.py`、`orchestrator.py`、`task_scores.py`）**：`complete_audit()` 在同一数据库事务中将采纳的两席 `selected_runs` 写入 `task.completed` 与 `audit.settled`；`settlement_tx()` 优先按 `selected_runs` 绑定计分并沿用原幂等唯一键，防止同席额外启动错记或重复计分。
   - **单席恢复保护有效否决（`pool_dispatch.py`、`orchestrator.py`）**：冻结恢复选席 `select_resume_reviewers()` 仅丢弃无效/冲突的技能回执席位并保留有效席；`review_vote_runs()` 与 `content_index.review_problems()` 锁定已成立的有效 `FAIL`，防止同席后续运行静默覆盖否决。
2. **裁决中心「Agent 池 · 独立审查材料」只读优化（`review_store.py`、`monitor.py`、`native-center.js`）**：
   - 已办结记录（已发布、已退役、初审/终审未采用）默认归入底部折叠区，展开后严格只读无主操作按钮；
   - 新增顶部四类状态筛选（待我处理 / 待验证 / 已办结历史 / 全部记录）与一键收起/展开，补充无同版材料包候选与原卡历史提醒；
   - 审查员优先展示已校验来源的可读节点名，未知长 ID 回退为短前缀。

## 验收范围与新增回归测试

- 对照清单确认 20 个受管界面文件全部衔接冻结前驱 `v1.6.38`，变化文件数为 0；数据库结构 7 和既有四个部署步骤不变。
- 新增回归测试 ← 踩坑日期：
  - `tests/test_v1639_skill_review_architecture.py` ← 2026-12-21（sound 漏标回执获分、页眉 FAIL 与末行 PASS 冲突分裂、同席多启动计分绑定、单席恢复与有效否决保护、普通任务不受影响回归）；
  - `tests/test_v1639_release.py` ← 2026-12-22（前驱 `v1.6.38` 历史记录与界面基线契约校验）；
  - `development/review-ingress/tests/test_materials_context.py`、`development/review-ingress/tests/test_materials_projection.cjs` ← 2026-12-21（裁决中心已办结默认折叠、四类筛选、可读节点名与未知 ID 回退、只读防误操作）。
- 测试与独立审查回执应各自绑定对应源码清单指纹。
