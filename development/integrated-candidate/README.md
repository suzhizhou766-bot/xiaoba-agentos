# 小八 AgentOS v2.0.4

小八 AgentOS 现已统一收口至单一根目录 `/Users/suzhizhou/Documents/小八AgentOS 2.0`，集中承载线上后台常驻服务、实时生产数据库与内层权威源码总仓。本版完成核心加固、macOS CI 接入与四刀源码瘦身及 `doctor` 全量只读化（详见[本版说明](docs/RELEASE_V2.0.4.md)、[v2.0.3 历史草稿清理](docs/RELEASE_V2.0.3.md)、[v2.0.2 主说明精简](docs/RELEASE_V2.0.2.md)、[v2.0.1 目录收口说明](docs/RELEASE_V2.0.1.md)与[v2.0.0 性能优化说明](docs/RELEASE_V2.0.0.md)）。

## 1. 统一目录结构与防篡改边界

- **外层实时运行区（`/Users/suzhizhou/Documents/小八AgentOS 2.0`）**：存放当前激活版本的运行源码（受 `SOURCE_MANIFEST.json` 的 `SHA-256` 数字指纹保护）、`.runtime/` 生产数据库（`agentos.sqlite3`）、待审经验原件（`memory-outbox/`）以及 `.runtime/releases/` 不可变发布包集合。请勿直接手改外层受管文件。
- **内层权威研发仓（`/Users/suzhizhou/Documents/小八AgentOS 2.0/xiaoba-agentos`）**：唯一可编辑的源码树（`development/` 与 `monitor/`）、Git 版本历史、元数据库快照副本与历次发版档案。
- **第二大脑知识库（`/Users/suzhizhou/Documents/私人助理/第二大脑`）**：固定物理目录名不随软件版本改名，活动发布仅维护规则与状态节点，业务技能与价值文件独立存放于 `私人助理/` 对应目录。

## 2. 唯一命令行入口与监看界面

- **命令行入口**：`~/.agents/skills/xiaoba-agentos/scripts/xiaoba`（Codex 同步入口 `~/.codex/skills/xiaoba-agentos`），配合同目录 `verify-release` 先校验活动配置与发布清单指纹再执行命令；校验失配立即停止（fail-closed）。
- **浏览器监看与裁决入口**：小八监看中心 `http://127.0.0.1:8799/`（统一集成运行总览、裁决中心 `#review`、后台 Agent 池与创作工作台；启停脚本位于 `/Users/suzhizhou/Documents/私人助理/工具/小八监看/`）。

## 3. 核心治理原则

- **动态 Agent 池协作与独立审查**：审查与协作节点均由用户在监看中心「后台 Agent」池按需开启并实测，不设默认写死名单，也不自动改模型或换账号。需审任务至少取得两份彼此独立的合格结论才进入本地裁判；满足未参与执行且非作者条件时，宿主可按 `docs/OPERATIONS.md` 规范凭 `task-host-complete` 结算记录补一票（两票不能同为宿主）。
- **经验双审与人工终审门禁**：软件版本发布与索引重建均不会自动批准待审经验。新经验候选须先经独立价值评分，再由用户本人在裁决中心分别完成初审与终审（两次批准绑定同一候选哈希、通过证据与敏感检查并完成 KnowLP 索引复验）后方可正式发布；已发布正式经验不因失败次数自动淘汰，退役一律由用户终审决定。

## 4. 关键文档索引

- 运维、恢复与复用分规则：[docs/OPERATIONS.md](docs/OPERATIONS.md)
- 多节点分工与独立审核接口：[docs/COLLABORATION.md](docs/COLLABORATION.md)（配合 `私人助理/skills/collaboration-core/SKILL.md`）
- 经验分类与受控验证规则：[docs/EXPERIENCE_TRIALS.md](docs/EXPERIENCE_TRIALS.md) · [docs/EXPERIENCE_LOOP.md](docs/EXPERIENCE_LOOP.md)
- 发布验收与版本标识分层：[docs/ACCEPTANCE.md](docs/ACCEPTANCE.md) · [docs/VERSIONING.md](docs/VERSIONING.md)
