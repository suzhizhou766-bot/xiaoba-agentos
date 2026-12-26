# v1.6.25 验收与回退门槛

> 说明：本文件界定 v1.6.25 的必要验收项与回退条件，不替代正式双审、构包、切换与线上回验。

承接线上 `v1.6.24`（提交 `68babc4`，活动源码清单 `824e1bc1a41f7c8fb740b289b85b11d5d891cc7f273ed15f2f722ac6206e2429`）。

## 必要验收项

1. **静态预检（`release_preflight.py`）**：裸版本 `1.6.25`、前驱哈希 `824e1bc1a41f7c8fb740b289b85b11d5d891cc7f273ed15f2f722ac6206e2429`、15 项 UI 资产正反向哈希（其中 `server.py`、`monitor_review_backend.py` 与 `monitor-review-center.js` 3 项相对 `v1.6.24` 变更、12 项一致）、语法与零 `.pyc`、禁词检查及无作者/执行者/审查者冲突全部 `ok: true`。
2. **全量基线回归**：`run_parallel_suites.py` 四套 Python 套件（`core`、`ingress`、`architecture`、`monitor`）全部 `ok: true`（0 failures / 0 errors），且 `monitor/tests/` 下全部 Node 前端单测（`test_overview_status.cjs`、`test_review_progress.cjs`、`test_v1625_value_queue_ui.cjs`）全绿通过。
3. **独立双审与构包**：使用 Agent 池 2 个与本轮作者和执行者完全独立的审查节点完成独立验收，双方给出唯一 `FINAL_ACCEPTANCE: PASS`，随后通过 `build_release.py` 构建不可变发布包并完成复制现场三阶段演练及线上只读预检（0 写入）。
4. **用户终端切换、包外安装与现场回验**：用户终端依次执行 `switch_release.py preflight`、`switch_release.py apply`、`xiaoba review-ui-install --apply` 并重启监看中心；确认两处 `verify-release`、`xiaoba doctor --json`（含 `memory_review.formal_auto_retirement == false` 与 `config_consistency.ok == true`）、`xiaoba content-notes-sync --verify`、Worker 进程指纹与 8799 监看中心全部正常。

## 回退条件

- `switch_release.py apply` 内置原子校验与事务回滚；如切换或包外 UI 安装后 `verify-release`、`doctor` 或 8799 监看中心出现异常，可按既定发版流程回指 `.runtime/releases/v1.6.24`，并用 `v1.6.24` 包内的受管资产恢复 3 个外部文件（`integrations/review-center/server.py`、`工具/小八监看/monitor_core/review_backend.py`、`工具/小八监看/monitor-review-center.js`）后重启监看中心。
