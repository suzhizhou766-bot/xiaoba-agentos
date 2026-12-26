# 小八 AgentOS v2.0.4

## 前置修复、云端 CI 接入与四刀瘦身收口

### 1. 基础加固与云端 CI（PR #66–#68）
- **PR #66**：清单排除 3D 导演台构建产物目录，并在并行测试运行器中自动绑定前驱发布包。
- **PR #67**：普通经验审查（`method` / `rule`，`new_experience`）引入统一 `receipt_verdict()` 结论解析与 `memory.value_assessed` v4 事件（新增 `verdicts`、`verdict_conflict`），双席结论分歧计入价值评分 `disagreement` 进入初审（不引入 FAIL 一票否决），交付正文与裁判事件显式呈现分歧摘要，裁决中心只读透传 v4 字段；v1–v3 历史事件保持兼容。
- **PR #68**：将阻碍跨机测试的硬编码用户家目录路径收敛为 `Path.home()` / `$HOME`（本机路径逐字不变），归档前驱发布标签并落地 GitHub Actions `macOS CI`（自动校验源码清单、拉取并校验前驱归档标签、运行四套并行测试与干净构包）。

### 2. 四刀源码瘦身与只读诊断化（PR #69–#72）
- **第一刀（PR #69）**：删除已退役的 `evolution` 配置块与未调用读取属性，清理零引用的 `RETAINED_SUFFIXES` 常量、`content_index._VERDICT` 正则及 2 份过期说明文档（`AGY_DESKTOP_FOLLOW.md`、`V1.5.2_MEMORY_FIXES.md`）。
- **第二刀（PR #70）**：保持 B01–B24 规则文本及每条底线标记数量不变（总计 `477 → 477`），将绑定在旧补位测试上的 26 条底线标记迁至保留路径等价/防复活测试，拆除 `orchestrator`、`health`、`recovery`、`build_release`、`config` 中的旧备用补位实现及 `standby_health.py` 与 4 份旧补位专属测试，保留历史 `standby.substituted` 事件只读兼容与 `QoderAdapter` 11 条底线测试。
- **第三刀（PR #71）**：清除无生产调用的旧补位残留符号（`allow_legacy_standby_cover`、`standby_agents`），修复 `doctor` 甲类运行区写入使其严格保持只读，统一 `monitor/小八3D导演台/.gitignore` 与清单的 `/dist/` 忽略规则。
- **第四刀（PR #72）**：将 `doctor` 的 KnowLP 健康探测改为纯只读静态检查（校验图谱目录、关键索引与脚本存在性、路径边界及 `rg` 可用性，不再触发真实检索或向 `.runtime/knowlp/trajectory.jsonl` 追加探针记录），并新增 `tests/test_task_knowlp_recall_chain.py` 覆盖真实任务的 KnowLP 检索链回归。

### 3. 版本簿记与前驱绑定
- 软件版本递增至 `2.0.4`，`docs/DEPLOYMENT.json` 前驱清单指纹严格绑定线上已激活的 `v2.0.3`（`16628aee890225a041219cbdb67b3cb2abcb4974bb9e5e154ffbb7d62219625e`），`v2.0.3` 不可变包原样归档至标签 `archive/release-v2.0.3`；部署步骤保持既有 4 项不变，数据库结构维持 Schema 7；`tests/test_deployment_predecessor_binding.py` 补齐 `v2.0.3 → v2.0.4` 血统断言。
- 20 项受管监看与裁决界面目标中仅更新 `monitor_config.py`、`workflow_query.py`、`server.py` 共 3 项，其余 17 项及 3D 导演台无变动。

## 发版分档、测试基线与已知限制

- **发版分档**：本版修改了 `src/` 核心运行源码，按前驱 `v2.0.3` 分档工具判定为 `regular`（常规档），须通过四套并行全量回归测试（`3,985` 项）及 Agent 池两个独立审查节点的发布验收双审（最终结论以独立双审记录与正式包凭据为准）。
- **已知限制**：
  1. **异步价值审查路径**：两席结论分歧透出与 `verdict_conflict` 计分目前在同步双审路径完整落地，异步待价值评分派审路径仍沿用既有单卡队列机制，尚未统一并入同一实时分歧展示路径。
  2. **`doctor` 不再端到端验证 KnowLP**：自第四刀起，`doctor` 仅对 KnowLP 图谱与检索桥做只读静态完整性检查，不再执行真实 `knowlp_query.py` 子进程查询也不写 `trajectory.jsonl`；端到端检索运行态由回归测试与真实任务检索链回执承担，本地 `doctor` 通过不代表实时检索子进程零异常。
  3. **KnowLP 实时检索仅剩图谱检索**：当前线上环境未独立安装 `rg`（ripgrep）且后台服务 `PATH` 不包含 `rg`，已按用户决策维持仅图谱检索运行态；`doctor` 会将 `checks.rg.ok=false` 标记为只读降级提示而不误拦切版与开工，正文全文精确搜词与未入图谱正文扫描能力暂不启用（且图谱 0 命中时检索桥会上报 `degraded`）。
