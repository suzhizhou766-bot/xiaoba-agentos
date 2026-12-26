# v1.6.25 状态机租约全闭环、B09 共享身份契约、审查崩溃对账与冻结恢复选席保全

> 说明：本版承接已上线 `v1.6.24`（提交 `68babc4`，活动源码清单 `824e1bc1a41f7c8fb740b289b85b11d5d891cc7f273ed15f2f722ac6206e2429`），按 2026-11-30 全库审查与整改报告的第二批规划，系统性收口 Worker 写入执行权与精确释放（R1 / R10）、节点移除与待评分诊断契约（O3 / O10 与 `doctor.memory_review` 口径清理）、B09 配置字节与数据库身份一致化（R3）、审查指派世代与崩溃对账（R4），以及冻结任务恢复选席保全与显式替补（R5）。前置发布绑定已按线上 `v1.6.24` 完整值写入 `docs/DEPLOYMENT.json` 的 `from_source_manifest_sha256`；软件版本唯一声明点 `pyproject.toml` 已设为 `1.6.25`。最终构包、切换与线上采用均以正式独立双审回执及用户终端授权为准。

## 问题背景与根因（2026-11-30 全库审查 / 2026-12-02 实操复现）

1. **R1 剩余 6 个写事务租约围栏分支缺口**：
   - `v1.6.24` 仅覆盖运行记录与审计结算；协作完成（`complete` + `collaboration.work_completed`）、失败结算（`fail`）、`retry_or_fail`（未校验 `attempts`）、`freeze_task`（含 `needs_info`）、`hold_constraint_task` 以及 `judge.breakdown` / `judge.decided` 仍存在未在同事务核验 `(task_id, attempt, running, live lease)` 或先写事件再改状态的拆分窗口。
2. **R10 长驻 Worker 顶层异常全表释放租约**：
   - `cli_groups/maintenance_ops.py` 顶层异常分支无条件调用全表 `store.expire_running_leases()`，即使异常发生在认领任务之前，或本机并发存在 `xiaoba run --once` 正在执行其他任务，也会误清他方活跃租约。
3. **O3 节点移除先取消 tmux 等待再核对修订号**：
   - `xiaoba_review/agent_pool.py:change()` 在事务和 `expected_revision` 校验之前提前调用 `self.tmux.cancel_waiting(node_id)`，导致多标签过期修订移除或节点不存在时产生误取消副作用。
4. **O10 待价值评分 HTTP 投影丢弃阻断诊断与 `doctor.memory_review` 旧自动淘汰口径**：
   - `xiaoba_review/monitor.py:value_review_queue()` 未透传 `queue_status`、`queue_error` 与 `allowed_actions`，使冲突或异常待评分项在网页仍显示普通派工按钮；同时 `doctor["memory_review"]` 与随包 `config/agentos.json` 仍残留 `retire_after_failed_reuses: 2`，与正式经验人工终审退役口径冲突。
5. **R3 B09 配置与数据库身份校验分散**：
   - 裁决后端 `backend-state.json` 仅记录配置路径而无解析字节 `config_sha256`、数据库 `(dev, ino)` 与进程世代；同路径覆写配置或替换数据库文件时，旧进程快照与磁盘失步却未被拦下；Worker 空闲自动价值评分分支也绕过了与普通认领相同的门禁位置。
6. **R4 审查指派硬退出残留 `running` 与收票/认定拆分提交**：
   - `backends.py` 仅靠 `finally` 释放 `running`，硬退出后任务卡死；`receive` 与 `attest` 分开提交，且 `attest` 只检查历史上是否出现过 `backend_started`，未在提交点绑定当前指派世代与冻结任务卡摘要。
7. **R5 新任务周榜排序与冻结任务恢复选席耦合（2026-12-02 实操复现）**：
   - `worker_roster()` 仅对 `workflow.phase == 'review'` 过滤名单；普通双审与技能审查冻结恢复时重新调用 `select_reviewers -> choose_pair`，周榜换榜或后续改模型会丢弃已完成一侧的有效冻结回执，且 `task-resume` 不支持显式指定替补节点。

## 本版变更范围

1. **R1 全部正式写事务租约围栏闭环**：
   - `store_common.py`、`store.py`、`store_tasks.py`、`store_memory.py`、`experience_workflow.py`、`orchestrator.py`：
   - 新增 `LeaseLostError(ValueError)` 与 `append_event_for_attempt()`；为 `complete()`、`fail()`、`retry_or_fail()`、`freeze_task()`、`hold_constraint_task()`、`complete_worker_with_memory_candidate()`、`complete_audit()` 统一落位单事务 `BEGIN IMMEDIATE` 下的 `(task_id, expected_attempt, running, lease_until > now)` 核验，并将 `collaboration.work_completed`、`review.needs_info`、`execution.budget_exhausted`、`output_hygiene.quarantined`、`judge.breakdown`、`judge.decided` 并入对应状态写事务原子提交；保留 `complete_manually` / `fail_manually` / `complete_host` 人工结算授权路径。
2. **R10 Worker 精确租约释放**：
   - `store_tasks.py`、`orchestrator.py`、`cli_groups/maintenance_ops.py`：
   - 新增 `EventStore.release_task_lease(task_id, expected_attempt)`；`Orchestrator` 记录本次认领的 `active_lease = (task_id, attempt)`，正常返回时清空、未捕获异常时保留；`run` 与 `run --once` 顶层异常仅释放本次持有的精确 `(task_id, attempt)`，认领前异常只记录 `leases_released=0` 诊断而不碰任何运行中租约。
3. **O3 节点移除与 tmux 等待取消同事务化**：
   - `development/review-ingress/xiaoba_review/resource_tmux.py`、`agent_pool.py`：
   - 新增 `TmuxChannel.cancel_waiting_tx(db, node_id)`，在 `AgentPool.change()` 的 `BEGIN IMMEDIATE` 事务内通过节点查找、修订号与幂等检查后再原子取消等待任务，并在事务提交后幂等退休适配器资源。
4. **O10 价值评分 HTTP 投影、前端阻断展示与 `doctor.memory_review` 口径清理**：
   - `development/review-ingress/xiaoba_review/monitor.py`、`monitor/monitor-review-center.js`、`health.py`、`config/agentos.json`：
   - `/api/agent-pool/value-review-queue` 返回 `queue_status`、经脱敏处理的 `queue_error` 与 `allowed_actions`，`/api/agent-pool/value-review-dispatch` 拒绝 `blocked_event` 而不写 `started`；网页对 `blocked_event` 显示「待人工核对」与诊断文本且不渲染派工按钮。
   - `doctor["memory_review"]` 改为明示 `formal_auto_retirement: false`、`retirement_policy: "manual_final_review_only"` 及可选的 `legacy_retire_after_failed_reuses_declared`；随包 `config/agentos.json` 移除遗留 `retire_after_failed_reuses` 键，旧配置文件仍完全兼容加载。
5. **R3 B09 共享配置字节摘要、数据库身份与进程世代契约**：
   - `config.py`、`health.py`、`review_ui_assets/server.py`、`monitor/monitor_core/review_backend.py`、`cli.py`、`cli_groups/maintenance_ops.py`、`orchestrator.py`：
   - `AppConfig.load()` 单次读取原始字节记录 `config_sha256`、`file_identity(db)` 与 `process_generation`；`Center` 与 `review_backend.py` 在 `backend-state.json` 写出完整身份快照并在 `Center.verify()` 拦下同路径换内容与数据库文件替换；`monitor_database_identity()`、`config_consistency()` 与 `runtime_identity_check()` 统一核验；`Orchestrator._dual_agent_side_effect_gate()` 统一门禁空闲自动价值评分与普通认领两条双 Agent 副作用入口；包外 UI 清单扩充至 15 项（新增 `monitor_review_backend.py`，同步更新 `server.py` 与 `monitor-review-center.js`）。
6. **R4 审查指派世代、冻结卡摘要与单事务回执提交及崩溃对账**：
   - `development/review-ingress/xiaoba_review/review_store.py`、`backends.py`、`monitor.py`、`value_queue.py`：
   - `backend_started` 记录 `generation`、`card_digest`、`pid`；新增 `commit_backend_receipt()` 在单事务内原子校验执行权、最新世代、冻结卡摘要并完成收票/认定/筹备/释锁；`attest()` 校验最新世代与冻结卡摘要；新增 `reconcile_assignment_tx()` 与 `reconcile_request()` 在派工前先重放待送 outbox、自动对账 dead-PID 的 `identity_pending` 有效回执或清理孤儿 `running`，且旧世代失败不污染节点健康状态。
7. **R5 冻结任务恢复选席保全与显式替补**：
   - `pool_dispatch.py`、`store_tasks.py`、`orchestrator.py`、`cli_groups/parser_spec.py`、`cli_groups/daily_ops.py`：
   - 新增 `select_resume_reviewers()`，与首派 `select_reviewers() / choose_pair()` 彻底解耦：恢复任务时按冻结身份与已校验回执保全已完成席位，不受周榜变化或后续节点模型改动影响，并拦截模型改动后的同源碰撞；`xiaoba task-resume` 新增可选 `--substitute <node_id>` 支持用户显式换席；Worker 恢复执行时落账 `task.resume_roster_selected` 明确记录每席选席理由。

## 新增回归测试清单（← 踩坑日期）

- **R1 全量 6 处写事务租约围栏、防孤儿裁判事件与普通任务 E2E 回归** ← 2026-11-30（全库审查 R1 / 唯一十条第 1 条）：
  - `tests/test_v1625_hardening.py`：`test_r1_stale_worker_blocked_across_collaboration_fail_retry_freeze_hold_and_judge`、`test_r1_orchestrator_returns_lease_lost_without_orphan_judge_events`、`test_r1_manual_host_settlement_and_normal_task_e2e_remain_unaffected`。
- **R10 长驻 Worker 异常精确释放与并发双卡隔离回归** ← 2026-11-30（全库审查 R10）：
  - `tests/test_worker_safety.py`：`test_worker_error_releases_the_lease`（升级底线测试，覆盖认领后精确释放不伤并发卡与认领前零释放）；
  - `tests/test_v1625_hardening.py`：`test_r10_stale_attempt_release_cannot_expire_reclaimed_attempt_and_recovers_cleanly`。
- **R3 B09 同路径换内容、数据库替换检测、统一双 Agent 门禁与 `doctor.memory_review` 口径回归** ← 2026-11-30（全库审查 R3）：
  - `tests/test_v1625_hardening.py`：`test_r3_same_path_content_swap_and_db_swap_caught_everywhere`、`test_doctor_memory_review_reports_manual_final_review_only_and_shipped_config_cleaned`。
- **O3 节点移除事务化与 O10 待评分阻断诊断前后端回归** ← 2026-11-30（全库审查 O3 / O10）：
  - `development/review-ingress/tests/test_v1625_review_hardening.py`：`test_o3_stale_revision_missing_and_duplicate_remove_never_cancel_tmux_wait`、`test_o10_http_value_queue_diagnostics_and_blocked_event_refusal`；
  - `monitor/tests/test_v1625_value_queue_ui.cjs`：覆盖正常未派、事件冲突阻断、评分中、待补材料 4 类界面与按钮渲染。
- **R4 审查指派世代绑定与 4 断点崩溃恢复矩阵回归** ← 2026-11-30（全库审查 R4）：
  - `development/review-ingress/tests/test_v1625_review_hardening.py`：`test_r4_crash_after_claim_reclaimed_and_stale_generation_rejected`、`test_r4_crash_after_receive_before_attest_reconciles_without_rerunning_adapter`、`test_r4_crash_after_outbox_pending_before_ack_replays_delivery_only`。
- **R5 冻结恢复跨周换榜保全、模型变动同源防护与 `--substitute` 显式换席回归** ← 2026-11-30 / 2026-12-02（全库审查 R5）：
  - `tests/test_v1625_hardening.py`：`test_r5_resume_preserves_completed_seat_despite_weekly_ranking_change`、`test_r5_model_change_on_preserved_seat_and_collision_rejection`、`test_r5_explicit_substitute_via_cli_task_resume`。
- **前驱绑定与 15 项包外 UI 清单升级链回归**：
  - `tests/test_deployment_predecessor_binding.py`（绑定现役 `v1.6.24` `824e1bc1…`）、`tests/test_card59.py`（`test_v1625_asset_upgrade_starts_from_published_v1624`）、`tests/test_w3_single_source.py`、`tests/test_adversarial_round1_fixes.py`。

## 数据与发布边界

- 数据库结构版本保持 schema 7，不新增表、列、索引或迁移步骤；沿用现有 4 条已执行 `DEPLOYMENT.json` 步骤（逐字节不变）。
- 包外 UI 资产清单扩充至 15 项，本次共变更 3 项：`integrations/review-center/server.py`、`工具/小八监看/monitor_core/review_backend.py`、`工具/小八监看/monitor-review-center.js`。
- 正式切换、包外 `xiaoba review-ui-install --apply` 与监看中心重启均由用户本人在终端执行；验收与回退细则见 [ACCEPTANCE_V1.6.25.md](ACCEPTANCE_V1.6.25.md)。
