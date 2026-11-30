# v1.6.23 监看中心两项操作修复：裁决材料直达原卡与任务卡状态筛选登记

> 说明：本版基于已上线 `v1.6.22`（提交 `29e9a3149993a14fe3d93e34cd0cc1571b519b5b`，活动源码清单 `f13d28755cab75d617d53d7c02e61dea006c4b98aadf15d1643ef0a320b4088a`）单独提取两项监看中心修复，仅包含本补丁（19 个文件，补丁 SHA-256 `fb0c08a6c38b0f393ccb3553a56dc921cf5319c3f413d0a3c214390fe6dd125a`）及本次发版所需元数据，保留开发主树并行工作与其余待办至后续版本。前置发布绑定已按线上 `v1.6.22` 完整值写入 `docs/DEPLOYMENT.json` 的 `from_source_manifest_sha256`；软件版本唯一声明点 `pyproject.toml` 已设为 `1.6.23`。最终构包、切换与线上采用均以正式独立双审回执及用户终端授权为准。

## 用户反馈与根因（2026-11-29 / 2026-11-30）

1. **裁决中心「Agent 池独立审查材料」缺少原卡操作入口（2026-11-29 用户反馈，2026-11-30 8799 现役复核）**：
   - 现役 `v1.6.22` 展开审查材料后只显示任务与回执文本，把审查请求的冻结态误显示为「历史已失效」，提示回原卡处理却没有直接跳转入口；已发布候选深链也会回落到其他条目。
2. **监看中心「任务卡」页顶部状态统计不能点击筛选且缺少台账登记动作（2026-11-29 用户反馈，2026-11-30 8799 现役复核）**：
   - 现役 `v1.6.22` 在「全部」列表点击「待发（6）」后仍显示全部 70 张，历史推断完成卡（41 张）与台账登记完成混计，详情区只展示原文而无发卡、回执核对、退回、重发和完成登记。

## 本版变更范围

1. **裁决中心同版本审查材料直达原卡与版本绑定保护**：
   - `development/review-ingress/xiaoba_review/review_store.py`、`monitor.py`、`native-center.js`、`page.js` 与 `monitor/monitor-review-center.js`：
   - 按完整候选编号与正文 `SHA-256` 绑定原卡；同版材料按原卡当前阶段提供「进入原卡裁决」（待初审）、「查看原卡可用操作」（已初审待验证，进入视口可操作「需要修改」「不予采用」及受控终审按钮）或「查看原卡与裁决结果」（已办结结果页）。
   - 当关联的是旧版正文、正文已改版或链接版本无效时，明确阻断裁决操作并提示回到「独立审查材料」核对新版，保留具体回执查看入口；正式业务裁决权限保持由用户本人操作。
2. **任务卡状态精确筛选与发卡台账登记**：
   - `monitor/monitor_core/taskcards.py`、`monitor/monitor_core/modules/taskcards.py`、`monitor/xiaoba-monitor.html`、`monitor/monitor-review-center.js`：
   - 顶部八项状态均可点击精确筛选（与搜索词交集生效，零张状态展示空列表）；历史卡单列展示，不混入台账已完成统计。
   - 新增 `POST /api/taskcards/events` 与详情操作区，按卡片当前状态流转并登记发卡、回执登记、核对通过、退回返工、重发和完成；基于文件修订号与台账锁做乐观并发校验与回执哈希核验，首次有效登记自动创建台账。
3. **包外 UI 安装清单与单源投影扩展**：
   - `development/integrated-candidate/scripts/create_manifest.py`、`src/xiaoba_agentos/review_ui_install.py`、`src/xiaoba_agentos/review_ui_assets/manifest.json`：
   - 受管包外 UI 资产由 12 项扩展为 14 项，新增 `monitor_taskcards.py`（→ `工具/小八监看/monitor_core/taskcards.py`）与 `monitor_taskcards_routes.py`（→ `工具/小八监看/monitor_core/modules/taskcards.py`），并将 14 项 `before_sha256` 精确对齐线上 `v1.6.22`。

## 新增回归测试与浏览器实点复验（← 2026-11-29 / 2026-11-30 用户反馈）

- **裁决入口后端与前端契约回归** ← 2026-11-29 裁决材料缺原卡入口反馈：
  - `development/review-ingress/tests/test_review.py`：`test_materials_link_same_version_to_initial_feedback_without_writes` 等同版材料只读关联回归；
  - `development/integrated-candidate/tests/test_card52b_formal_review.py`：`test_materials_fresh_draft_does_not_link_old_packet_to_new_body`（改版后旧材料不误绑新正文）；
  - `monitor/tests/test_review_progress.cjs`（13 项 JavaScript 回归覆盖审查进度与材料入口）。
- **任务卡台账与 HTTP 路由回归** ← 2026-11-29 任务卡筛选与登记反馈：
  - `monitor/tests/test_taskcards.py`：`test_browser_revision_detects_card_and_outside_cli_updates`、`test_concurrent_writes_with_one_revision_commit_once`、`test_register_receipt_checks_version_and_hash_after_path_replacement`、`test_returned_card_can_receive_revised_file_at_same_path`、`test_guard_transitions_and_immediate_projection_on_http`。
- **包外安装清单与单源投影契约回归** ← 2026-11-30 14 项受管 UI 部署对齐：
  - `development/integrated-candidate/tests/fixtures/review-ui-v1.6.22.json`、`tests/test_card59.py`、`tests/test_w3_single_source.py`（`test_all_targets_resolve_and_exist`）、`tests/test_adversarial_round1_fixes.py`、`tests/test_deployment_predecessor_binding.py`。
- **隔离浏览器真实点击回归（2026-11-30，同源 19 文件补丁）**：
  - 裁决入口复验（`工作区/监看中心-裁决入口与任务卡-发版交接/裁决入口浏览器回执.json`）：验证待初审、已初审待验证、已办结、旧版、改版与非法链接 6 类场景的导航、视口定位、按钮启停与防误裁决拦截；
  - 任务卡复验（`工作区/监看中心-裁决入口与任务卡-发版交接/任务卡浏览器回执.json`）：验证从 9 张卡筛出 6 张「待发」、历史单列、搜索叠加，并完整实走 `issue → receipt → returned → issue → receipt → verified → done` 共 7 次登记且页面重载保持完成态（0 未捕获 JS 报错）；
  - 现役 8799 基线对照记录见 `工作区/监看中心-裁决入口与任务卡-发版交接/现役只读点击记录.json`。

## 数据与发布边界

- 数据库结构版本保持 schema 7，不新增表、列、索引或迁移步骤；沿用现有 4 条已执行 `DEPLOYMENT.json` 步骤（逐字节不变）。
- 包外 UI 资产本次共变更 4 项：`工具/小八监看/xiaoba-monitor.html`、`工具/小八监看/monitor-review-center.js`、`工具/小八监看/monitor_core/taskcards.py`、`工具/小八监看/monitor_core/modules/taskcards.py`。
- 正式切换、包外 `xiaoba review-ui-install --apply` 与监看中心重启均由用户本人在终端执行；上线后按 `ACCEPTANCE_V1.6.23.md` 对 8799 实点回验。
- 验收与回退细则见 [ACCEPTANCE_V1.6.23.md](ACCEPTANCE_V1.6.23.md)。
