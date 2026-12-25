# 当前开发状态说明

本仓库为权威源码仓库，不在此文件写死线上运行版本号。

- **查询线上活动版本**：以 `/Users/suzhizhou/Documents/小八AgentOS 2.0/.runtime/releases/index.json` 的 `current_release` 指针为准，统一运行 `~/.agents/skills/xiaoba-agentos/scripts/verify-release` 回读实际 `current_release` 与 `release_dir`。
- **工作区近期事项与待办**：登记于 `/Users/suzhizhou/Documents/私人助理/工作区/README.md`。
- **候选版本号唯一声明点**：`development/integrated-candidate/pyproject.toml` 中的 `[project] version`。
- **历史架构复盘参考**：`docs/reviews/2026-11-21-nine-lens-system-audit/README.md` 与 `docs/architecture-topology/README.md`。
