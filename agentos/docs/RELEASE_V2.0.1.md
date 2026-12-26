# 小八 AgentOS v2.0.1

## 主运行目录与统一权威仓库目录收口（`/Users/suzhizhou/Documents/小八AgentOS 2.0`）

1. **裁决中心运行根动态跟随配置 `project_dir`**（`src/xiaoba_agentos/review_ui_assets/server.py`）：
   - 将默认 `ROOT` 更新为 `/Users/suzhizhou/Documents/小八AgentOS 2.0`；当未显式传入 `root` 参数（如生产环境以 `--config` 启动 `Center`）时，`self.root` 自动取已加载配置中的 `project_dir`（缺省时在重命名过渡窗口内平滑兼容旧路径），确保主运行目录重命名为带空格的 `小八AgentOS 2.0` 后，`memory-outbox` 候选文件相对路径校验、发布锁与保留物账本路径均严格自洽。
2. **监看中心与配套运维脚本默认路径对齐**（`monitor/monitor_core/config.py`、`scripts/install_monitor_director.py`、`scripts/inventory_unregistered.py`、`config/agentos.json`、`scripts/build_second_brain.py`）：
   - `monitor_core/config.py` 默认 `agentos_project`、`config/agentos.json` 模板、第二大脑 `系统当前态.md` 生成器、`install_monitor_director.py`（新增可选 `--project` 参数）及 `inventory_unregistered.py` 统一对齐至 `/Users/suzhizhou/Documents/小八AgentOS 2.0`，同时保留切换前的安全存在性回退。

## 发版分档与新增回归测试

- 本版涉及 `server.py`、`monitor_core/config.py` 与配置模板，数据库结构版本维持 7 且 `tests/fixtures/schema_fingerprint.json` 不变，由前驱 v2.0.0 分档工具定为**常规档**，进入 Agent 池两个独立审查节点双审验收并完成四套并行回归测试（最终验收结论以独立双审记录与正式包凭据为准）。
- 新增回归测试 ← 踩坑 2026-12-25：
  - `tests/test_astra_portal_cache_invalidation.py` 新增 `test_center_derives_root_from_config_project_dir_with_spaces`，验证 `Center(config_path=...)` 在未显式传 `root` 且 `project_dir` 含空格（如 `小八AgentOS 2.0`）时正确绑定 `self.root` 并成功完成候选详情读取与哈希核验。

## 安装范围

- 数据库结构仍为 7，`SQLite synchronous=FULL` 与 `_secure_permissions()` 不变，四个历史部署步骤不变，前驱严格绑定线上 v2.0.0 源码清单。
- 20 个受管界面文件中仅更新 `monitor_config.py` 与 `server.py` 共 2 项；`xiaoba-monitor.html`、`monitor-review-center.js` 与导演台 `director.html` 相对 v2.0.0 无变化。
- 8 项工具（ElevenLabs、OriginCut、OriginCut小八记忆、motion-explainer、密钥、框选目标视频稳像、治理、达芬奇）与深色浮光主题继续按用户确认延期/另案。模型和认证配置不变。
