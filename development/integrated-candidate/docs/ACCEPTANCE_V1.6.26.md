# v1.6.26 验收与回退门槛

> 说明：本文件界定 v1.6.26 的必要验收项与回退条件，不替代正式双审、构包、切换与线上回验。

承接线上 `v1.6.25`（提交 `1178bbb`，活动源码清单 `e00e2b2fa6778ddfa9e8e20bd773f5cd1386e581c6a94e711c7e9035cd85131e`）。

## 必要验收项

1. **静态预检（`release_preflight.py`）**：裸版本 `1.6.26`、前驱哈希 `e00e2b2fa6778ddfa9e8e20bd773f5cd1386e581c6a94e711c7e9035cd85131e`、17 项 UI 资产正反向哈希（其中 `monitor_config.py`、`monitor_system.py`、`xiaoba-monitor.html`、`monitor-review-center.js`、`monitor_atlas.py`、`xiaoba_monitor.py` 共 6 项相对 `v1.6.25` 变更或新增，其余 11 项一致）、语法与零 `.pyc`、禁词检查及无作者/执行者/审查者冲突全部 `ok: true`。
2. **全量基线回归**：`run_parallel_suites.py` 四套 Python 套件（`core`、`ingress`、`architecture`、`monitor`，含新增 `monitor/tests/test_atlas.py`）全部 `ok: true`（0 failures / 0 errors），且 `monitor/tests/` 下全部 Node 前端单测全绿通过。
3. **真实浏览器实操验真**：以隔离监看实例加载新版 `xiaoba-monitor.html` 与 `AtlasModule`，实测点击「动效图鉴」标签（`#atlas`）在 iframe 中正常呈现 276 项图鉴且零控制台报错、零 CSP 拦截、深海/浅海主题跟随主页面联动。
4. **独立双审与构包**：使用 Agent 池 2 个与本轮作者和执行者完全独立的审查节点完成独立验收，双方给出唯一 `FINAL_ACCEPTANCE: PASS`，随后通过 `build_release.py` 构建不可变发布包并完成复制现场三阶段演练及线上只读预检（0 写入）。
5. **用户终端切换、包外安装与现场回验**：用户终端依次执行 `switch_release.py preflight`、`switch_release.py apply`、`xiaoba review-ui-install --apply` 并重启监看中心；确认两处 `verify-release`、`xiaoba doctor --json`、`xiaoba content-notes-sync --verify`、Worker 进程指纹与 `http://127.0.0.1:8799/#atlas` 全部正常。

## 回退条件

- `switch_release.py apply` 内置原子校验与事务回滚；如切换或包外 UI 安装后 `verify-release`、`doctor` 或 8799 监看中心出现异常，可回指 `.runtime/releases/v1.6.25`，移除新增的 `工具/小八监看/monitor_core/modules/atlas.py`，并用 `v1.6.25` 受管资产与主仓 `v1.6.25` 基线恢复外部监看文件后重启监看中心。
