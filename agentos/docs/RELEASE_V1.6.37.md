# v1.6.37 监看中心官方图标、KnowLP 轨迹接入与技能审查契约收口候选

前驱为 v1.6.36。本版合并三项改动及配套测试、版本声明，数据库结构保持 7 不变，独立审查及生产切换尚未进行：

1. **监看中心四款官方智能体图标**：智能体池、任务动态、详情及架构拓扑展示本机官方图标（支持多人任务和深浅色）。
2. **KnowLP v3.0.12 被动轨迹日志整合**：
   - `scripts/knowlp_query.py` 与 `src/xiaoba_agentos/memory.py` 新增调用方标记（`--caller` / `KNOWLP_CALLER`，默认 `agentos`）；
   - `memory.py:index_sha256()` 与 `scripts/switch_release.py:snapshot()` 排除 KnowLP 运行时追加的 `trajectory.jsonl` 与 `feedback_log.jsonl`，确保检索及 `doctor` 健康探针不会引起静态索引指纹漂移或切版 `scene changed after preflight` 误拦；
   - `monitor/monitor_core/modules/overview.py` 新增只读聚合 `read_knowlp_telemetry()` 暴露 `ops.knowlpTelemetry`（拒绝软链、有界读取、隔离损坏行、将 `AgentOS health probe` 单独计数不污染业务热点），并在 `xiaoba-monitor.html` 运行台账卡片展示命中热点、零命中盲区与调用方统计。
3. **技能审查提示词结论契约收口**：`src/xiaoba_agentos/content_index.py` 的 `skill-review-prompt` 明确写入 `FINAL_ACCEPTANCE: PASS` 与 `FINAL_ACCEPTANCE: FAIL` 字面量，使适配器和裁判的结论强约束在技能审查上完整生效。

## 识别规则

智能体池与拓扑使用节点显示名称。任务列表和详情沿用执行者记录，按顺序显示可识别的产品图标，每种产品只出现一次，多位执行者名称在原列内换行。架构拓扑为图标和开关预留空间，使用与现有主题一致的卡片底色，保留四款产品的完整名称。无记录和未知名称使用通用标记。任务名、作者和模型字段不参与品牌识别。未改动执行者数据、任务类型图标、状态、派工和连接设置。

## 图像来源

四个产品共五张本机资源，均以 PNG 嵌入主页，无需从网络加载图标。Antigravity 2.42.0 和 DeepSeek Harness 0.3.0-rc.4 使用各自 icon.icns 的 ic07 图像。Codex 26.1215.41732 使用 icon-codex-light.png 和 icon-codex-dark-color.png，等比缩至 128 像素，跟随既有主题选择。CodeBuddy Code 2.191.3 使用安装包 vendor/assets/icon.png 的 150 像素原图。按图片自身留白设置显示尺寸。

## 验收范围

- 对照清单确认 20 个受管界面文件中只有 `xiaoba-monitor.html` 与 `monitor_overview.py` 变化。保留数据库结构 7 和既有四个部署步骤，核对前驱摘要。
- 检查单个和多个执行者、重复与未记录名称、深浅色、拓扑延迟加载与重排；确认中文正文、原名、键盘焦点和详情打开行为保持可用。
- 检查 KnowLP `trajectory.jsonl` 追加不改变 `index_sha256`、`--caller` 透传 `KNOWLP_CALLER`、`read_knowlp_telemetry` 空态/损坏行/软链拒绝及页面 XSS 转义；检查 `skill-review-prompt` 含完整 `FINAL_ACCEPTANCE: PASS` / `FINAL_ACCEPTANCE: FAIL` 字面量及历史技能审查记录兼容。
- 新增回归测试：`tests/test_v1637_knowlp_and_skill_contract.py`、`monitor/tests/test_v1637_knowlp_ui.cjs` ← 2026-12-20。
- 新旧图标切换和大图对照只在离线预览中展示。测试和审查证据应各自绑定对应源码指纹。
