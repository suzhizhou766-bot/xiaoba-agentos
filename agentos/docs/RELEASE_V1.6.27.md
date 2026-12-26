# v1.6.27 建议命中核对账、今日运行台账与双审材料阶段投影升级

> 说明：本版承接已上线 `v1.6.26`（提交 `64284ef`，活动源码清单 `9fd7534c536f9dadea00bcc0ba1ad8e8c9c1e0d1ff2cc8a0d24298507af5cd96`），合入用户已批准并经独立验收的三项日常链路与审查体验升级：建议命中账与执行者核对回执、监看中心总览今日运行台账与正式复用排名空态/异常态分离、双审材料按阶段「下一步由谁处理」与旧版本阻断。前置发布绑定已按线上 `v1.6.26` 完整值写入 `docs/DEPLOYMENT.json` 的 `from_source_manifest_sha256`；软件版本唯一声明点 `pyproject.toml` 已设为 `1.6.27`。最终构包、切换与线上采用均以正式独立双审回执及用户终端授权为准。

## 本版变更范围

1. **第一项：建议命中账、执行者核对回执与中文否定词召回过滤（`advice_ledger.py`、`pending_matching.py`、`bridge.py`、`cli.py`、`cli_groups/{daily_ops,memory_ops,parser_spec}.py`、`delivery.py`、`docs/EXPERIENCE_LOOP.md`）**：
   - 新增 `src/xiaoba_agentos/advice_ledger.py`：复用既有 `events` 事件链记录 `memory.advice_hit_recorded`（路由/提交冻结命中，尽力写入不阻断主路由）与 `memory.advice_disposition_recorded`（执行者适用/不适用/待核对回执，幂等重放、改判须带 `revises`），不新增数据库表、列或 schema 版本；
   - 新增 CLI 命令 `memory-advice-record --receipt <JSON>` 与只读 `memory-advice-view [--candidate-id|--task-id|--route-id|--day|--limit]`，并在既有任务视图 `show`、`task-delivery-view`、`receipt-log` 挂载只读 `advice_dispositions`；
   - 强化证据与隔离边界：「适用」必须绑定既有 `memory-application-record` 应用记录或已验收交付事件（只给交付时从该交付接受的申请反查该任务该候选唯一应用记录），显式给出与按交付反查两种应用来源解析后统一重核成品与执行证据文件哈希并校验交付成品版本一致，「不适用」不得同时声明应用记录；同一 `hit_id` 跨路由/任务按命中实际绑定任务（含纯路由唯一派生任务）分域隔离，选择器按 `AND` 唯一定位且跨任务证据/冲突选择器/多解全部原子拒绝；审计、审查、验证壳与发布验收任务在命中登记（含纯路由）、结论登记与冻结快照回读三处统一隔离；每条记录恒标 `normal_retrieval=false`、`counts_as_formal_reuse=false`，绝不写审批或计入正式复用分；兼容旧数据（冻结快照与历史应用记录只读回读）；
   - `pending_matching.explain` 剔除同一小句内位于中文偏好否定词（不要/不需要/无需/不加/别加/拒绝/排除等，不含「移除/去除/去掉」等操作动词）之后的词面并将被排除项记入 `negated_keywords`，防止“只要干净字幕，不要任何装饰效果”类反例误召回，同时不影响 `problem_key` 精确匹配与正面陈述词面。

2. **第二项：监看中心总览今日运行台账真实字段与正式复用排名空态/异常态分离（`monitor/monitor_core/modules/overview.py`、`monitor/xiaoba-monitor.html`、`review_ui_assets/manifest.json`）**：
   - `overview.py` 扩展 `today_ledger()` 投影真实结果标签、执行者（按 `ri_sources` 解析动态池节点名，缺失显式写「未记录执行者」）、完成时间（仅取真实完成时间戳按 `Asia/Shanghai` 格式化，缺完成证据显式写「未记录」，绝不用更新时间或候选作者补位）与尝试次数单列；
   - 新增 `_ranking_result()` 为 `permanentRanking` 显式输出 `state`（`ok` / `empty` / `degraded` / `error`），严格区分「今日或历史暂无记录的正常空态」与「表/列缺失、数据库不可读或异常记录隔离的降级/错误态」；
   - `monitor/xiaoba-monitor.html` 升级今日运行台账为五列表格（任务、结果、执行者、完成时间、尝试次数），正式复用排名按 `data-state` 分态渲染 `empty` / `degraded` / `error` / `ok`，断连时清空 `State.ops` 防止残留旧数据；
   - 包外受管 UI 资产清单保持 17 项结构不变：归档 `tests/fixtures/review-ui-v1.6.26.json`，`review_ui_assets/manifest.json` 仅升级 `monitor_overview.py` 与 `xiaoba-monitor.html` 两项（`before_sha256` 精确绑定已上线 `v1.6.26`），其余 15 项不变。

3. **第三项：双审材料按阶段「下一步由谁处理」、原卡操作授权与旧哈希阻断（`development/review-ingress/xiaoba_review/review_store.py`、`development/review-ingress/xiaoba_review/native-center.js`）**：
   - `ReviewStore.decision_materials()` 在同一只读数据库连接内复用 `experience_workflow.trial_summary()` 为每条材料投影权威 `validation` 对象（含 `available`、`state`、`ready`、`required`、`kind`、`route`、`checks`、`reasons`、`disagreement`、`rounds_used`、`trial_count`），绝不仅凭 `candidate_status` 推断可终审，投影异常时 fail-closed 降级为 `available: false`；
   - `native-center.js` 结合后端 `validation` 与唯一授权字段 `candidate_action`，精确区分待初审、待关联/待启动、验证中、已暂停（带原因）、待用户确认依据、待补材料、待应用验收证据、验证受阻、具备终审条件与可终审人工裁决各阶段及责任方，所有跳转按钮落至对应原卡操作入口而不在此页代做裁决；旧版本（旧哈希）材料阻断触发新版裁决。

## 新增回归测试清单（← 来源日期）

- **第一项：建议命中账、执行者核对回执与否定词召回过滤回归** ← 2026-12-10（用户批准并独立验收三项升级）：
  - `development/integrated-candidate/tests/test_advice_ledger.py`（路由/提交命中落账、执行者适用/不适用/待核对回执、改判链、按命中分域隔离、跨任务证据与冲突/多解选择器原子拦截、成品版本一致性、纯路由与冻结快照审查隔离、否定词召回过滤、旧数据回读）
  - `development/integrated-candidate/tests/test_acceptance_item1_advice_receipt.py`（独立验收：原话/改述/反例样本与回执证据链）
  - `development/integrated-candidate/tests/test_indep_accept_item1_receipt.py`（独立验收：跨任务分域消歧与 AE 字幕三例正反召回）
- **第二项：监看中心今日运行台账与正式复用排名空态/异常态分离回归** ← 2026-12-10（用户批准并独立验收三项升级）：
  - `monitor/tests/test_card07_overview_projections.py`、`monitor/tests/test_overview_status.cjs`（后端与前端投影契约扩展）
  - `monitor/tests/test_acceptance_item2_ledger.py`、`monitor/tests/test_indep_accept_item2_ledger.py`、`monitor/tests/test_indep_accept_item2_ledger_ui.cjs`（独立验收：真实结果、未记录执行者、真实完成时间与尝试次数分离、空态与异常态分离）
- **第三项：双审材料阶段投影、原卡授权与旧哈希阻断回归** ← 2026-12-10（用户批准并独立验收三项升级）：
  - `development/review-ingress/tests/test_review.py`、`development/review-ingress/tests/test_materials_projection.cjs`
  - `development/review-ingress/tests/test_acceptance_item3_materials.cjs`、`development/review-ingress/tests/test_indep_accept_item3_materials.cjs`、`development/review-ingress/tests/test_indep_accept_item3_materials_backend.py`（独立验收：全阶段下一步与责任方、原卡跳转授权、旧哈希阻断与终审未就绪防误判）
- **前驱绑定与 17 项包外 UI 清单升级链回归** ← 2026-12-10（v1.6.27 发版准备）：
  - `development/integrated-candidate/tests/test_deployment_predecessor_binding.py`（绑定现役 `v1.6.26` `9fd7534c…`，保留 `v1.6.25` 作过期前驱反例，4 条已执行步骤哈希逐字节不变）
  - `development/integrated-candidate/tests/test_card59.py`（归档 `review-ui-v1.6.26.json` 并新增 `test_current_asset_upgrade_starts_from_published_v1626`）、`development/integrated-candidate/tests/test_review_ui_install.py`（新增 `test_shipped_manifest_accepts_existing_v1626_install_and_upgrades_only_changed`，验证 15 项不变 + 2 项幂等升级）

## 数据与发布边界

- 数据库结构版本保持 `schema 7`，不新增表、列、索引或迁移步骤；沿用现有 4 条已执行 `DEPLOYMENT.json` 步骤（逐字节不变）。
- 正式双审、构包、复制现场演练、用户终端切换、`xiaoba review-ui-install --apply` 与监看中心重启均按发版门禁顺序执行；验收与回退细则见 [ACCEPTANCE_V1.6.27.md](ACCEPTANCE_V1.6.27.md)。
