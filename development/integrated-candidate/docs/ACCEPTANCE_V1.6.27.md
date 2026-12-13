# v1.6.27 验收与回退门槛

> 说明：本文件界定 v1.6.27 的必要验收项与回退条件，不替代正式双审、构包、切换与线上回验。

承接线上 `v1.6.26`（提交 `64284ef`，活动源码清单 `9fd7534c536f9dadea00bcc0ba1ad8e8c9c1e0d1ff2cc8a0d24298507af5cd96`）。

## 必要验收项

1. **静态预检（`release_preflight.py`）**：裸版本 `1.6.27`、前驱哈希 `9fd7534c536f9dadea00bcc0ba1ad8e8c9c1e0d1ff2cc8a0d24298507af5cd96`、17 项 UI 资产正反向哈希（仅 `monitor_overview.py` 与 `xiaoba-monitor.html` 2 项相对 `v1.6.26` 升级，其余 15 项一致）、语法与零 `.pyc`、禁词检查、Agent 池就绪节点检查及无作者/执行者/审查者冲突全部 `ok: true`。
2. **全量基线回归**：`run_parallel_suites.py` 四套 Python 套件（`core`、`ingress`、`architecture`、`monitor`，含本次三项升级新增的全部回归与独立验收测试）全部 `ok: true`（0 failures / 0 errors），且 `monitor/tests/` 与 `development/review-ingress/tests/` 下全部 7 个 Node `.cjs` 前端单测全绿通过。
3. **发布分档与第二大脑生成校验**：通过上一版不可变包（`v1.6.26`）内建分档工具计算本版档位为 `regular`（`migration` 列表为空，schema 保持 7，既有 4 条已执行部署步骤逐字节不变）；`build_second_brain.py` 在隔离目录生成的知识树通过单根树与双链校验。
4. **独立双审、构包与演练**：由主控按隔离候选冻结哈希选派 Agent 池 2 个独立审查节点完成独立验收，双方给出唯一 `FINAL_ACCEPTANCE: PASS`，随后通过 `build_release.py` 构建不可变发布包并完成复制现场演练及线上只读预检（0 写入）。
5. **用户终端切换、包外安装与现场回验**：按 B09 切版顺序先停旧监看中心，再由用户终端依次执行 `switch_release.py preflight`、`switch_release.py apply`、`xiaoba review-ui-install --apply`（仅更新 `overview.py` 与 `xiaoba-monitor.html` 两项）并重启监看中心；确认两处 `verify-release`、`xiaoba doctor --json`、`xiaoba content-notes-sync --verify`、Worker 进程指纹与 `http://127.0.0.1:8799/` 全部正常。

## 回退条件

- `switch_release.py apply` 内置原子校验与事务回滚；本版不修改数据库结构（仍为 schema 7）且不新增部署步骤。如切换或包外 UI 安装后 `verify-release`、`doctor` 或 8799 监看中心出现异常，可回指 `.runtime/releases/v1.6.26`，并用 `v1.6.26` 受管资产恢复 `工具/小八监看/monitor_core/modules/overview.py` 与 `工具/小八监看/xiaoba-monitor.html` 后重启监看中心。
