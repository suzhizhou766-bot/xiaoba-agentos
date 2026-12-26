# 小八 AgentOS v1.6.35 版本说明

前驱为 v1.6.34（`agentos_source_manifest_sha256`：`a40157155d491ea661d11bbe3bf2739da8aef01ab89e8433559d6cc0048da74e`）。数据库结构保持 7，已执行部署步骤保持四项，模型、认证、审批权限与不自动代批规则不变。

## 8 项缺陷修复与回归测试（遵循发版流程第 10 条）

| 2026-12-19 发现的问题 | 本版行为 | 新增回归测试 ← 踩坑日期 |
|---|---|---|
| 开放审查席位 1 缺更换入口且旧交互用 `prompt()` | 审查节点 1 与 2 均提供内联节点下拉与替换原因表单（保留历史，刷新不丢输入） | `test_v1635_ui_fixes.cjs`、`test_v1635_fixes.py` ← 2026-12-19 |
| 节点因未结算指派拒绝修改时缺定位链接 | 冲突提示带上 `request_id` 与 `/open-review?request=<id>`，Agent 池抽屉用安全 DOM 渲染可点击链接 | `test_v1635_fixes.py`、`test_v1635_ui_fixes.cjs` ← 2026-12-19 |
| 长错误列表把关键首行挤出可见区 | 抽屉在“错误尾部（已脱敏 · 仅末段）”上方置顶显示“错误首行摘要” | `test_v1635_ui_fixes.cjs` ← 2026-12-19 |
| AGY 预检 `loadCodeAssist: EOF` 误判伤健康 | 显式归类 `pre_prompt_eof`（`transient` / `external_disconnect` / `preserve_node_health=True`），提示代理网络抖动（如 `127.0.0.1:7890`）；模型/权限硬失败不受影响 | `test_v1635_fixes.py` ← 2026-12-19 |
| `backend_failed` 丢失核心诊断摘要 | 在事件、节点失败记录和异常文本中保留脱敏 `first_line`、`error_tail`、`failure_class`、`exit_code`、`pool_failure_code` | `test_v1635_fixes.py` ← 2026-12-19 |
| 裁决中心点“原卡裁决”左侧不自动定位 | 自动展开折叠退回组、仅滚动 `#rcList` 容器居中并触发脉冲高亮，支持连续跳转复触 | `test_v1635_ui_fixes.cjs` ← 2026-12-19 |
| 终审弹窗 12 项证据把确认框挤到底部 | 将 `.rc-basis-confirm-row` 置顶到可折叠 `.rc-basis-evidence-details` 上方，并拆分“材料未就绪”与“请勾选确认框”提示 | `test_v1635_ui_fixes.cjs`、`test_review_ui_frontend_contract.py` ← 2026-12-19 |
| 今日台账漏掉直办事件；周评分拆开改名模型 | `today_ledger` 并入同日 `task.direct_completed`（按 `real_task.id` 去重，标注“宿主直办 / 直办已完成”）；`weekly_agent_model_scores` 仅合并已实测等价改名 `Gemini 4 Hydrogen (XHigh)` → `Gemini Hydrogen (XHigh)` 并保留 `raw_models`（`Neon` 与 `Hydrogen` 严格分开） | `test_v1635_overview_fixes.py` ← 2026-12-19 |
| 正式经验复用需手工 3 步并易错传正文哈希 | 新增 CLI `memory-formal-reuse-record --receipt <json>`，自动算已发布 `.md` 正文 SHA-256，串行登记直办完成＋正式调用＋复用应用（严禁代为验收，返回 `#review` 链接） | `test_v1635_formal_reuse_bundle.py` ← 2026-12-19 |

## v7 Spatial Liquid Glass 界面升级

- 浅色 `Studio Pearl` / 深色 `Obsidian Aurora` / 跟随系统三态外观，统一覆盖监看中心（6 个管理视图＋`/open-review`）、提示词导演台（`monitor/director.html`）和 3D 导演台（`monitor/小八3D导演台/`，含 `vite build` 与 105 项单测）。
- 桌面端悬浮圆角毛玻璃侧边栏在进入导演台 / 3D 导演台 / 动效图鉴时自动收折为 `66px` 图标 Dock，顶栏合并为单行 `54px` 并仅在创作页展示单一「单独打开 ↗」与「重载」按钮。
- 保留 100% 真实 API、真实数据、全部 DOM ID 与 JS 契约，零演示数据混入。
- 外部仓库 `工具/小八动效与视觉图鉴库/` 的配套 `atlas-v7.css` 已暂存于 `/Users/suzhizhou/Documents/私人助理/工作区/小八AgentOS-v1.6.35-发版/atlas-v7/`，切换正式版后按其 README 引入即可生效。

## 历史与遗留范围说明

- 仓库外盘点的 7 项未登记工具（`OriginCut`、`OriginCut小八记忆`、`motion-explainer`、`密钥`、`框选目标视频稳像`、`治理`、`达芬奇`）经用户确认与小八关联不大，本版不纳管。
- 完整发布测试、双独立审查回执、构包与只读切换演练结果均以绑定本版 `SOURCE_MANIFEST.json` 的实际记录为准。
