# v1.6.24 价值评分与 `NEEDS_INFO` 跨入口收口、总览动态投影、技能发布席位门禁及生成区规则对齐

> 说明：本版承接已上线 `v1.6.23`（提交 `d7b2da15a7b55c2bfc401e6eb6c76693995bc890`，活动源码清单 `c0d52da90db763affdf3ec95c6d333b589f1875b61ada307383fdb33821ee1c2`），按分批稳健收敛策略合入 14 文件隔离验证补丁、开发工作树有效改动、`NEEDS_INFO` 首次投递返回闭环、`skill-publish` 多节点独立审查席位门禁，以及第二大脑生成区规则与盘点契约对齐。前置发布绑定已按线上 `v1.6.23` 完整值写入 `docs/DEPLOYMENT.json` 的 `from_source_manifest_sha256`；软件版本唯一声明点 `pyproject.toml` 已设为 `1.6.24`。最终构包、切换与线上采用均以正式独立双审回执及用户终端授权为准。

## 问题背景与根因（2026-11-29 / 2026-11-30）

1. **CLI 默认价值审查运行器构造失配与批量状态虚报（R2 · 2026-11-29 九项复盘 / 2026-11-30 全库审查）**：
   - `value_queue._default_value_review_runner` 旧实现引用已移除的 `BackendRunner`，且 `cli_groups/memory_ops.py` 批量派工未汇总逐项失败状态与退出码。
2. **双票齐备含 `NEEDS_INFO` 时跨入口误报「等待双审回执」且首次派工未先投递收件箱（O1 · 2026-11-29 / 2026-11-30）**：
   - 含 `NEEDS_INFO` 的有效双票不触发淘汰或入初审，候选合法留在待价值评分队列；CLI/Worker 未调用 `ReviewStore.deliver()`，HTTP `OpenReviewModule.perform()` 在路由函数返回后才调用 `deliver()`，导致首次派工返回与回读误落入 `waiting_receipts` 并允许无效重派。
3. **Worker 审计结算与运行记录租约校验缺口（R1 部分 · 2026-11-30）**：
   - `start_agent_run`、`finish_agent_run` 与 `complete_audit` 需在写事务内统一核验 `status='running'` 及有效租期 `_lease_live_tx`，防止租约超时被接管后的旧 Worker 写入运行或审计结算。
4. **监看首页总览计数失真与静态拓扑旧标题（O5 / O8 / O9 · 2026-11-30）**：
   - 首页原展示固定 `/ 2` 与漏统计终审/退回项的 `pendingReview: 0`；静态拓扑标题仍标“实时架构拓扑”。
5. **`xiaoba skill-publish` 跨自然周换榜误拒合法双审任务（2026-11-30 收尾实测发现）**：
   - `cli.py` 原调用 `active_names(config, purpose="review")` 经 `choose_pair` 仅返回下一单拟派的 2 个席位，跨周榜单轮换后将池内其余就绪审查节点的合法 PASS 回执排除在外，误报“通过审查的后台不足两个”。
6. **发版生成区旧规则文案与盘点脚本路径识别偏差（O2 / O7 · 2026-11-30）**：
   - `v152_extra_nodes.json` 与 `build_second_brain.py` 仍残留固定 `qodercli` 补位、“连续失败复用 2 次”自动退役及早期“17条待初审”静态快照；接口 `SKILL.md` 指向包内不存在的 `agentos/skills/collaboration-core/SKILL.md`；`inventory_unregistered.py` 仅读 `entity_source_path` 误报标准已发布技能，且 `inventory_exclusions.json` 仍保留已正式发布的 `minimax-h3-video-director`。

## 本版变更范围

1. **价值评分运行器、批量状态机与 `NEEDS_INFO` 跨入口首次返回闭环（R2 + O1）**：
   - `src/xiaoba_agentos/value_queue.py`、`src/xiaoba_agentos/cli_groups/memory_ops.py`、`development/review-ingress/xiaoba_review/monitor.py`、`monitor/monitor-review-center.js`：
   - 默认运行器实装 `ReviewStore -> BackendRegistry -> AgentPool` 并确保 `finally: backends.close()`；派工事件统一走 `store.record_value_review_dispatch(...)`。
   - CLI 批量派工按逐项回执汇总 `ok` / `partial` / 单一非成功状态 / 混合非成功态 `incomplete`，中断时返回 `unattempted_count` 且非全绿一律返回退出码 `1`。
   - CLI/Worker 与 HTTP `value_review_dispatch` 在执行后、读取队列前先完成 `deliver()` 收件箱投递与待登记引用重放，使首次返回即准确识别 `needs_info`（不写错误的 `waiting_receipts` 事件），前端展示「待补材料」与「查看审查意见」链接并拦截重复派工。
2. **Worker 运行记录与审计结算租约门禁（R1 审计与运行集）**：
   - `src/xiaoba_agentos/store_tasks.py`、`src/xiaoba_agentos/experience_workflow.py`、`src/xiaoba_agentos/orchestrator.py`：
   - `_lease_live_tx` 统一要求 `status='running'`、匹配 `attempts` 且 `lease_until > now`；`start_agent_run`、`finish_agent_run`、`complete_audit` 在 `BEGIN IMMEDIATE` 写事务内核验有效租约，结算异常分支先核对 `owns_lease` 避免旧 Worker 打回新租约（其余状态机写分支排入下一批专项）。
3. **监看总览动态投影与包外 UI 清单前驱绑定（O5 / O8 / O9）**：
   - `monitor/xiaoba-monitor.html`、`src/xiaoba_agentos/review_ui_assets/manifest.json`、`tests/fixtures/review-ui-v1.6.23.json`：
   - 总览 KPI 改为「裁决队列」（读 `State.review.online === true` 下的 `pending`）与「池节点测试通过 / 启用」（读 `State.nodeHealth` 动态池 `ready / enabled`），断连或不可读统一置 `—` 并清空残留画布；拓扑标题改为「历史双后台拓扑 · AGY + DSH」。
   - `manifest.json` 精确将 `xiaoba-monitor.html`（`before: 8bc3c8cf…`）与 `monitor-review-center.js`（`before: 24ac4375…`）绑定线上现役 `v1.6.23` 哈希。
4. **技能发布多节点独立审查席位门禁**：
   - `src/xiaoba_agentos/pool_dispatch.py`、`src/xiaoba_agentos/content_index.py`、`src/xiaoba_agentos/cli.py`：
   - 新增 `skill_publish_review_roster` 读取池内全部当前启用且测试就绪的审查节点及其 `(entry_program, model)` 独立性键；`review_problems` 核验至少两份彼此独立来源的唯一 `FINAL_ACCEPTANCE: PASS` 回执，同时约束冻结审查名单（`workflow.agents`）并排除来源任务协作/作者节点及非审查用途运行记录。
5. **生成区规则模板、随包接口技能与盘点契约更新（O2 / O7）**：
   - `docs/second_brain/v152_extra_nodes.json`、`scripts/build_second_brain.py`：更新《故障自愈与任务恢复》《记忆与发布边界》《长期复用门禁》《审核入口》，对齐动态 Agent 池、掉线/认证失败停下向用户报告、正式经验不因失败次数自动淘汰（一律经用户人工终审退役）及动态审核入口。
   - 双端同步更新 `development/interface/SKILL.md` 与 `.agents/skills/xiaoba-agentos/SKILL.md`（修复共享 `collaboration-core` 真实路径、明确 B20 链坏停派仅针对双 Agent 任务不阻断日常直办、`collaborate` 按池内协作节点分工、同步防复发唯一十条与补遗第 11–13 条提示），同步更新顶层 `README.md`、`START_HERE.md` 并归档 `docs/reviews/2026-11-29-nine-lens-v1622/README.md`。
   - `scripts/inventory_unregistered.py` 与 `config/inventory_exclusions.json`：识别 `skills/index.json` 中标准已发布技能的 `directory` / `entrypoint`（消除无 `entity_source_path` 时的误报），将治理回收目录 `_待删` 纳入顶层内部跳过集（避免已移入 `_待删/` 的退役代码目录被误报为漏登记），移除已正式发布的 `minimax-h3-video-director`，并按用户盘点裁决登记原位保留的 4 项工具目录（`工具/大羽复刻`、`工具/每日台账索引总目录`、`工具/dsh-purge`、`工具/dsh启动清理`）。

## 新增回归测试清单（← 踩坑日期）

- **CLI 默认价值审查运行器与批量退出码契约回归** ← 2026-11-29 / 2026-11-30（R2 / 补遗第 13 条）：
  - `tests/test_w2_h_value_queue_and_cli.py`：`test_default_value_dispatch_uses_real_pool_and_reports_no_ready_node`、`test_default_batch_reports_unsuccessful_dispatches`；
  - `tests/test_value_dispatch_batch_status.py`：`test_actual_empty_pool_cannot_report_success`、`test_empty_queue_is_a_successful_noop`、`test_batch_summary_agrees_with_each_receipt`、`test_omitted_id_agrees_with_explicit_failure`、`test_changed_candidate_keeps_previous_receipts_and_stops`。
- **价值评分 `NEEDS_INFO` 跨入口首次返回与防重派回归** ← 2026-11-29 / 2026-11-30（O1）：
  - `tests/test_w2_h_value_queue_and_cli.py`：`test_default_dispatch_and_current_needs_info`、`test_cli_first_value_dispatch_delivers_needs_info_immediately`；
  - `development/review-ingress/tests/test_card51.py`：`test_http_first_value_dispatch_returns_needs_info_and_blocks_redispatch`。
- **Worker 审计任务与运行记录租约抢占防护回归** ← 2026-11-30（R1 审计/运行集）：
  - `tests/test_experience_workflow.py`：`test_expired_worker_cannot_touch_audit_task_after_reclaim`、`test_worker_reports_lost_lease_when_reclaimed_before_audit_commit`；
  - `tests/test_card51_scoring.py`：`test_worker_scores_model_from_dispatched_roster_not_concurrent_pool_edit`（对齐 `expected_attempt` 传参）。
- **监看首页动态计数、断连置空与包外 UI 升级链回归** ← 2026-11-30（O5 / O8 / O9）：
  - `monitor/tests/test_overview_status.cjs`：Node VM 执行真实 HTML 片段覆盖 `5/5 & 25`、`0/0 & 0`、`1/3 & 4`、不可用、未定义及 `setConn("down")` 6 组场景；
  - `monitor/tests/test_card07_overview_projections.py`：移除硬编码本机路径兜底，自适应构包与开发树布局；
  - `tests/test_card59.py`：`test_overview_asset_upgrade_starts_from_published_v1623`（锁定 `xiaoba-monitor.html` 与 `monitor-review-center.js` 从现役 `v1.6.23` 升级的前驱/后态哈希）；
  - `tests/test_deployment_predecessor_binding.py`：绑定现役 `v1.6.23` 源码清单哈希 `c0d52da9…`。
- **公开 CLI `skill-publish` 跨周池席位与独立来源门禁回归** ← 2026-11-30（`9866a04d` 技能发布阻塞修复）：
  - `tests/test_content_index.py`：`test_cli_skill_publish_accepts_any_two_independent_ready_pool_nodes_across_weekly_rotation`、`test_cli_skill_publish_rejects_duplicate_source_disabled_node_and_frozen_roster_mismatch`。
- **第二大脑生成区规则、随包接口技能与盘点契约回归** ← 2026-11-30（O2 / O7 / 盘点纠偏）：
  - `tests/test_second_brain.py`：`test_generated_rules_drop_standby_qodercli_auto_retirement_and_static_counts`；
  - `tests/test_release_docs_contract.py`：`test_entry_skill_links_shared_collaboration_skill_and_pool_b20_scope`；
  - `tests/test_inventory_unregistered.py`：`test_published_skills_without_entity_source_path_and_updated_exclusions`。

## 数据与发布边界

- 数据库结构版本保持 schema 7，不新增表、列、索引或迁移步骤；沿用现有 4 条已执行 `DEPLOYMENT.json` 步骤（逐字节不变）。
- 包外 UI 资产本次共变更 2 项：`工具/小八监看/xiaoba-monitor.html` 与 `工具/小八监看/monitor-review-center.js`。
- 正式切换、包外 `xiaoba review-ui-install --apply` 与监看中心重启均由用户本人在终端执行；验收与回退细则见 [ACCEPTANCE_V1.6.24.md](ACCEPTANCE_V1.6.24.md)。
