# v1.6.26 小八动效与视觉图鉴库正式并入小八监看中心

> 说明：本版承接已上线 `v1.6.25`（提交 `1178bbb`，活动源码清单 `e00e2b2fa6778ddfa9e8e20bd773f5cd1386e581c6a94e711c7e9035cd85131e`），将新建的「小八动效与视觉图鉴库」（264 条全汉化 MIT 开源实时动效 + 12 项小八自有审美与实战库）作为同源内置模块正式并入小八监看中心（`127.0.0.1:8799`）。前置发布绑定已按线上 `v1.6.25` 完整值写入 `docs/DEPLOYMENT.json` 的 `from_source_manifest_sha256`；软件版本唯一声明点 `pyproject.toml` 已设为 `1.6.26`。最终构包、切换与线上采用均以正式独立双审回执及用户终端授权为准。

## 本版变更范围

1. **新增监看中心「动效图鉴」后端静态同源模块（`monitor/monitor_core/modules/atlas.py`）**：
   - 新增 `AtlasModule`（`id="atlas"`，`title="动效图鉴"`，`kind="view"`），对齐 `StageModule` 零额外进程、零额外端口与实时免重启读盘模式，挂载 `/atlas` 与 `/atlas/` 路由；
   - 严格隔离 CSP（`default-src 'none'; script-src http://127.0.0.1:<port>/atlas/; style-src ... 'unsafe-inline'; img-src ... data: blob:; frame-ancestors 'self'; frame-src 'none'`），禁止内联脚本、外链及越权调用裁决/Key 池接口；
   - 拦截隐藏文件（`.` 开头）、`..` / `%2e%2e` 路径穿越与越出目录访问（均返回 404），跨站 `Host` 沿用核心门禁返回 403；
   - 提供 `health()` 实时核验图鉴库 `index.html` 与 `data/catalog-zh.js` 完整性。
2. **默认配置与模块注册（`monitor/monitor_core/config.py`、`monitor/xiaoba_monitor.py`）**：
   - `config.DEFAULTS` 新增 `"atlas": {"dir": "../小八动效与视觉图鉴库"}`（相对监看中心目录解析至 `私人助理/工具/小八动效与视觉图鉴库`，可被 `monitor.json` 覆盖）；
   - `xiaoba_monitor.py` 注册 `AtlasModule` 至 `MODULES`。
3. **监看中心「动效图鉴」页签、主页面 CSP 放行与海洋玻璃融合（`monitor/monitor_core/modules/system.py`、`monitor/xiaoba-monitor.html`、`monitor/monitor-review-center.js`）**：
   - `SystemModule` 主页面 CSP 的 `frame-src` 同步放行同源 `http://127.0.0.1:<port>/atlas/`（防止浏览器拦截内嵌图鉴 iframe）；
   - 顶栏 `<nav class="tabs">` 新增「动效图鉴」标签（`#atlas`），`Tabs` 视图表同步注册 `atlas`；
   - 新增 `viewAtlas` 面板（含「重新载入」与「单独窗口打开」按钮）与 `<iframe id="atlasFrame">` 懒加载 `/atlas/?embedded=1`；
   - 嵌入模式自动透明透出监看中心底层海景，监听外层 `data-theme` 变更并向同源 iframe 同步深海暗场 / 浅海日光主题，同时透传指针坐标延续海洋玻璃追光体验；
   - 模块健康轮询纳入 `atlas` 与 `taskcards` 页签。
4. **包外受管 UI 清单扩充与盘点登记（`review_ui_install.py`、`create_manifest.py`、`manifest.json`、`inventory_exclusions.json`）**：
   - 包外受管 UI 资产清单由 15 项扩充至 17 项：新增 `monitor_atlas.py`（`工具/小八监看/monitor_core/modules/atlas.py`）与 `xiaoba_monitor.py`（`工具/小八监看/xiaoba_monitor.py`），并同步更新 `monitor_config.py`、`monitor_system.py`、`xiaoba-monitor.html`、`monitor-review-center.js`，本版共 6 项受管文件变更、11 项保持不变；
   - `config/inventory_exclusions.json` 登记 `工具/小八动效与视觉图鉴库` 为监看中心内置静态资产目录，消除盘点误报。

## 新增回归测试清单（← 来源日期）

- **动效图鉴模块路由、严格 CSP、路径穿越防护、热更新与健康检查回归** ← 2026-12-04（用户指令并入监看中心）：
  - `monitor/tests/test_atlas.py`：`test_serves_atlas_files_with_strict_csp_and_blocks_traversal`、`test_updated_files_are_served_without_restart`、`test_health_reports_missing_index_and_missing_catalog`、`test_health_warns_when_catalog_missing`、`test_default_config_declares_atlas_dir`。
- **前驱绑定与 17 项包外 UI 清单升级链回归**：
  - `tests/test_deployment_predecessor_binding.py`（绑定现役 `v1.6.25` `e00e2b2f…`）、`tests/test_card59.py`（归档 `review-ui-v1.6.25.json` 并新增 `test_v1626_asset_upgrade_starts_from_published_v1625`）、`tests/test_w3_single_source.py`（17 项单源投影校验）、`tests/test_adversarial_round1_fixes.py`（17 项 `TARGETS` 投影集合校验）、`tests/test_inventory_unregistered.py`（盘点排除表含 `小八动效与视觉图鉴库`）。

## 数据与发布边界

- 数据库结构版本保持 schema 7，不新增表、列、索引或迁移步骤；沿用现有 4 条已执行 `DEPLOYMENT.json` 步骤（逐字节不变）。
- 正式切换、包外 `xiaoba review-ui-install --apply` 与监看中心重启均由用户本人在终端执行；验收与回退细则见 [ACCEPTANCE_V1.6.26.md](ACCEPTANCE_V1.6.26.md)。
