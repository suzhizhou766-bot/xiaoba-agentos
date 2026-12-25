# 小八 AgentOS v2.0.2

## 主目录说明精简与历史草稿残留清理

1. **重写运行根目录 `README.md`**：
   - 彻底移除自 2026 年 10 月遗留至今的 4 段早期开发附言及已作废的旧版自动降级/退役旧述；
   - 按 `2.0` 现行单一根目录架构清晰梳理外层运行底座（`/Users/suzhizhou/Documents/小八AgentOS 2.0`）与内层权威源码总仓（`xiaoba-agentos/`）的职责边界、命令行与监看中心入口、动态 Agent 池治理规则及核心文档导航。
2. **受管界面清单前值血统收口、跨午夜单测时钟固定与前驱绑定**：
   - 将 `review_ui_assets/manifest.json` 中 `monitor_config.py` 与 `server.py` 的 `before_sha256` 推进对齐至线上 `v2.0.1` 的实际安装摘要（本版 20 项受管界面文件 `0` 项变更）；
   - 修复 `tests/test_astra_read_snapshot_safety.py` 中 `test_workday_multiday_non_empty_continuation_and_bad_reference_isolation` 对 `ledger.record()` 的固定时间戳绑定（消除跨过 `2026-12-25` 午夜后的系统时钟依赖）；
   - 软件版本递增至 `2.0.2`，`docs/DEPLOYMENT.json` 前驱清单指纹严格绑定线上已激活的 `v2.0.1`（`67e43372e349237a64291141633ee8b9027c348684b7099f8a42f41048ebe049`）。

## 发版分档与验证边界

- 本版未改动任何运行 Python/JS 代码、配置结构、数据库结构（维持 Schema 7）或 20 项受管监看界面文件；因同步推进 `review_ui_assets/manifest.json` 前值血统，按 `regular`（常规档）经 Agent 池两个独立审查节点双审验收并完成四套并行回归测试（`4,036` 项，最终验收结论以独立双审记录与正式包凭据为准）。
