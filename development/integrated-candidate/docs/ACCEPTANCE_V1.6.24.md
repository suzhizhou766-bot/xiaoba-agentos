# v1.6.24 验收与回退门槛

> 说明：本文件界定 v1.6.24 的必要验收项与回退条件，不替代正式双审、构包、切换与线上回验。

承接线上 `v1.6.23`（提交 `d7b2da15a7b55c2bfc401e6eb6c76693995bc890`，活动源码清单 `c0d52da90db763affdf3ec95c6d333b589f1875b61ada307383fdb33821ee1c2`）。

## 必要验收项

1. **静态预检（`release_preflight.py`）**：裸版本 `1.6.24`、前驱哈希 `c0d52da90db763affdf3ec95c6d333b589f1875b61ada307383fdb33821ee1c2`、14 项 UI 资产正反向哈希（其中 `xiaoba-monitor.html` 与 `monitor-review-center.js` 2 项相对 `v1.6.23` 变更、12 项一致）、语法与零 `.pyc`、禁词检查及无作者/执行者/审查者冲突全部 `ok: true`。
2. **全量基线回归**：`run_parallel_suites.py` 四套 Python 套件（`core`、`ingress`、`architecture`、`monitor`）全部 `ok: true`（0 failures / 0 errors），且 `monitor/tests/` 下全部 `node --test` 前端单测（`test_overview_status.cjs`、`test_review_progress.cjs`）全绿通过。
3. **5 路径前端冒烟（`browser_smoke_v1618.py`）**：30 秒内全绿。
4. **独立双审与构包**：使用 Agent 池 2 个与本轮作者和执行者完全独立的审查节点完成独立验收，双方给出唯一 `FINAL_ACCEPTANCE: PASS`，随后通过 `build_release.py` 构建不可变发布包并完成复制现场演练及线上只读预检（0 写入）。
5. **用户终端切换、包外安装与现场回验**：用户终端依次执行 `switch_release.py preflight`、`switch_release.py apply`、`xiaoba review-ui-install --apply` 并重启监看中心；确认 `verify-release`、`xiaoba doctor --json`、`xiaoba content-notes-sync` 全绿后，验证首页池节点/裁决队列动态计数、`skill-publish motion-transparent-assets` 发布及待价值评分队列派工状态。

## 回退条件

- `switch_release.py apply` 内置原子校验与事务回滚；如切换或包外 UI 安装后 `verify-release`、`doctor` 或 8799 监看中心出现异常，可按既定发版流程回指 `.runtime/releases/v1.6.23`，并用 `v1.6.23` 包内的受管资产恢复 2 个监看文件（`xiaoba-monitor.html`、`monitor-review-center.js`）后重启监看中心。
