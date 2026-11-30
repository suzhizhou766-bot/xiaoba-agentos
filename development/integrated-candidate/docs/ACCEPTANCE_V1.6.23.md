# v1.6.23 验收与回退门槛

> 说明：本文件界定 v1.6.23 的必要验收项与回退条件，不替代正式双审、构包、切换与线上回验。

承接线上 `v1.6.22`（提交 `29e9a3149993a14fe3d93e34cd0cc1571b519b5b`，活动源码清单 `f13d28755cab75d617d53d7c02e61dea006c4b98aadf15d1643ef0a320b4088a`）。

## 必要验收项

1. **静态预检（`release_preflight.py`）**：裸版本 `1.6.23`、前驱哈希 `f13d28755cab75d617d53d7c02e61dea006c4b98aadf15d1643ef0a320b4088a`、14 项 UI 资产正反向哈希（其中 4 项相对 `v1.6.22` 变更、10 项一致）、语法与零 `.pyc`、禁词检查及无作者/执行者/审查者冲突全部 `ok: true`。
2. **全量基线回归**：`run_parallel_suites.py` 四套 Python 套件（`core`、`ingress`、`architecture`、`monitor`）全部 `ok: true`（0 failures / 0 errors），且 `monitor/tests/test_review_progress.cjs` 13 项 JavaScript 测试全通过。
3. **5 路径前端冒烟（`browser_smoke_v1618.py`）**：30 秒内全绿，且同源补丁已完成裁决入口与任务卡隔离浏览器实点复验。
4. **独立双审与构包**：使用 Agent 池 2 个与补丁作者（Codex）和发布执行者（Antigravity）完全独立的审查节点（CodeBuddy + Qoder）完成独立验收，双方给出唯一 `FINAL_ACCEPTANCE: PASS`，随后通过 `build_release.py` 构建不可变发布包并完成三阶段复制现场演练（故障注入回滚、正式切换封存、包外 UI 4 项安装与幂等复验）及线上只读预检（0 写入）。
5. **用户终端切换、包外安装与 8799 回验**：用户终端依次执行 `switch_release.py preflight`、`switch_release.py apply`、`xiaoba review-ui-install --apply` 并重启监看中心；确认 `verify-release` 与 `xiaoba doctor --json` 全绿后，在 `http://127.0.0.1:8799/` 实点回验：
   - 任务卡页从「全部」点击「待发」，显示行数与统计一致且每行状态一致（零张状态为空）；
   - 裁决中心展开同版审查材料（如「建筑影像字幕」），点击「查看原卡可用操作」确认进入原卡可用操作区，验证已办结结果页与改版阻断提示（正式业务裁决由用户本人操作）。

## 回退条件

- `switch_release.py apply` 内置原子校验与事务回滚；如切换或包外 UI 安装后 `verify-release`、`doctor` 或 8799 监看中心出现异常，可按既定发版流程回指 `.runtime/releases/v1.6.22`，并用 `v1.6.22` 包内的受管资产恢复 4 个监看文件（`xiaoba-monitor.html`、`monitor-review-center.js`、`monitor_core/taskcards.py`、`monitor_core/modules/taskcards.py`）后重启监看中心。
