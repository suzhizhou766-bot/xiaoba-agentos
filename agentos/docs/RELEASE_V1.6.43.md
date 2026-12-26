# 小八 AgentOS v1.6.43

## 监看中心桌面修复

1. **裁决中心切页返回底部滚动位置保持**（承接 v1.6.42 上线回验遗留）：`aurora-glass.css` 将 `.rc-grid` 默认列宽对齐为审阅态列宽（仅在 `data-prism=revise` 展宽），消除切回裁决页首帧宽列转窄列导致的 102 像素高度差与滚动截断；`aurora-glass.js` 在列表宽度因侧栏收放变化时仅保持原已贴底位置，保留中段阅读位置、主动向上滚动与自动刷新不强拉到底。
2. **拓扑分组外框首次加载真实圆角对齐 R27**（承接 v1.6.42 上线回验遗留）：`xiaoba-monitor.html` 在拓扑视图入场缩放动画（`0.985×`）结束、取消及根元素外观类切换后同步重算矢量外框路径，无需调整窗口即可在首次绘制稳定后达到真实 R27，继续保持统一连续曲线与方案 01 五组标题居中。
3. **裁决队列“已退回”分组标题键盘焦点保持**（承接 v1.6.41 观察项）：`monitor-review-center.js` 在列表内容变化重建 DOM 后，同步恢复 `details[data-returned-list] > summary` 的键盘焦点（含无选中卡片场景，均采用 `preventScroll: true` 且不改写无选中态滚动位置），同时保持分组展开状态、普通选中卡片焦点与滚动位置。

## 核心核验依据契约修复

- **直办任务应用附 `history_pack` 的核验依据一致性**（2026-12-25 实测发现）：修复 `src/xiaoba_agentos/validation_basis.py` 中 `_proposal_payload` 为带 `history_pack` 的直办任务应用写入 `task_origin="historical_direct"` 提议事件时遗漏 `history_pack` 字段导致 `_events` 校验自拒（`malformed validation basis event fields`）的问题。
- **既有历史事件安全兼容**：新事件统一写入完整 `history_pack` 并纳入 `basis_sha256`；对 v1.6.42 已落盘、绑定真实 `memory.application_recorded` 与 `task.delivery_recorded` 的遗留直办提议事件（如 `3ed01115` 的 `aaa9d1af`），在完整复核应用内 `history_pack` 与文件哈希的前提下按原字段集恢复校验，同时继续严格拒绝无源应用的伪造事件和文件篡改。

## 发版分档与验收

- 本版同时改动核心业务模块 `validation_basis.py` 与监看中心界面，按 v1.6.42 上线规则由前驱程序判为**常规档**，进入 Agent 池两个独立审查节点双审验收，并完成四套回归测试与桌面 Chrome 159 真实浏览器复验（最终验收结论以独立双审记录与正式包凭据为准）。

## 新增回归测试（对应近期踩坑）

- 新增回归测试 ← 踩坑 2026-12-24：`monitor/tests/test_v1643_ui.cjs` 验证裁决页默认审阅列宽、侧栏收放仅保持原贴底位置且不强拉中段/主动上滚、拓扑矢量圆角在动画结束/取消与外观类切换后重算、首页行数严格小于 2500，以及“已退回”分组标题在内容重绘后的键盘焦点保持；并配套桌面 Chrome 159 真实浏览器端到端复验。
- 新增回归测试 ← 踩坑 2026-12-25：`tests/test_validation_basis.py` 新增 `test_direct_application_with_history_pack_delivery_roundtrips_and_confirms` 与 `test_legacy_v1642_delivery_historical_direct_basis_without_embedded_history_pack_recovers_safely`，覆盖公开 CLI `task-result-register` → `memory-application-record` → `task-delivery --user-decision` → `memory-trial-status` 闭环、v1.6.42 遗留事件恢复、文件篡改拒绝与无源应用伪造事件拒绝。

## 安装范围

- 数据库结构仍为 7，四个历史部署步骤不变，前驱严格绑定线上 v1.6.42 源码清单。
- 20 个受管界面文件中仅更新 `xiaoba-monitor.html` 与 `monitor-review-center.js`；导演台单页内容相对 v1.6.42 无变化。
- 8 项工具（ElevenLabs、OriginCut、OriginCut小八记忆、motion-explainer、密钥、框选目标视频稳像、治理、达芬奇）、审查加固建议与深色浮光主题均按用户确认继续延期/另案。模型和认证配置不变。
