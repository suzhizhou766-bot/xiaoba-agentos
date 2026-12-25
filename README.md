# 小八 AgentOS 2.0 权威源码与档案总仓

本目录（`/Users/suzhizhou/Documents/小八AgentOS 2.0/xiaoba-agentos`）是小八 AgentOS 的**唯一可编辑源码仓、版本历史库与发版档案归档处**。

## 1. 外层运行底座与本仓分工

- **外层统一运行根目录（`/Users/suzhizhou/Documents/小八AgentOS 2.0`）**：承载线上后台服务实时执行的受管运行代码（受 `SOURCE_MANIFEST.json` 数字指纹校验保护）及 `.runtime/` 生产数据库、待审经验原件与不可变发布包集合。**禁止直接手工修改外层运行文件。**
- **内层权威源码总仓（本目录 `xiaoba-agentos/`）**：所有功能开发、性能优化、文档修订与测试均在本目录内修改，经构包与切换脚本原子发布至外层运行根。

## 2. 本仓核心目录导航

| 目录 / 文件 | 作用说明 |
| --- | --- |
| [START_HERE.md](START_HERE.md) | 源码模块地图与 8 条常用运维/构包命令 |
| `development/integrated-candidate/` | AgentOS 核心引擎、命令行入口、发版工具与主测试集（软件版本号唯一声明于 `pyproject.toml`） |
| `monitor/` | 小八监看中心（`127.0.0.1:8799`）唯一权威源码与前端测试集 |
| `development/review-ingress/` | 动态 Agent 池、开放审查接入口与原生评分模块 |
| `development/architecture-center/` | 架构规格中心与模块边界定义 |
| `scripts/release_pipeline/` | 隔离场地验收、演练与发版编排辅助脚本 |
| `agentos.sqlite3` | `2.0` 升级前在线一致性复制的元数据库快照副本（已被 `.gitignore` 忽略，不上传远端） |
| `发版档案-v2.0.*` | `2.0` 系列各版本正式发布包、双审记录、终端切换脚本与独立回验凭据 |

## 3. 仓库安全边界

- 线上当前激活版本以 `/Users/suzhizhou/Documents/小八AgentOS 2.0/.runtime/releases/index.json` 的 `current_release` 指针与 `~/.agents/skills/xiaoba-agentos/scripts/verify-release` 回读结果为准。
- 推送公开远端仓库时，严禁纳入任何登录凭据、模型线路私有配置、`.runtime/` 生产数据库或未经审核的模型原始工作输出。
