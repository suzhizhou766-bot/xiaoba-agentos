# 小八 AgentOS v2.0.0

## 第一阶段：单事务读快照验链复用与批量预取

1. **只读事务即时快照与验链去重**（`src/xiaoba_agentos/read_snapshot.py`、`store_events.py`、`store_memory.py`）：`read_tx_scope(conn)` 进入时立即显式开启 `BEGIN` 只读事务以锁定一致性 MVCC/WAL 读视图，在同一线程与同一连接的活跃事务内复用一次完整从头验链（`verify_event_chain_tx`）、系统表存在性与验证扩展安装状态；一旦连接退出事务或 `total_changes` 变化即刻自动失效，退出作用域时回滚释放读锁，不跨请求或跨进程共享任何验链结果。
2. **审核队列与资格判定批量预取**（`experience_workflow.py`、`delivery_events.py`、`validation_evidence.py`、`validation_migration.py`、`validation_basis.py`、`experience_loop.py`、`formal_review.py`、`review_ui_assets/workflow_query.py`）：在单次读快照内对任务记录、审核记录、9 类任务级事件、验证血统与验证记录按分块（每批不超过 500 项）批量预取，消除 `N+1` 逐条查询与重复全链扫描，同时完整保留全部既有资格判定、证据校验与损坏链拒绝语义。

## 第二阶段：监看与裁决轻重接口分层、并发归并与一致性加固

1. **轻量探活与摘要接口分层**（`review_ui_assets/server.py`、`monitor/monitor_core/modules/review.py`）：新增 `GET /api/health`（核对 B09 配置哈希与数据库文件身份 `(dev, ino)`，回显非敏感 `config_sha256` 与 `process_generation`，绝不暴露 `csrf` 令牌）与 `GET /api/summary`（不含正文、候选文件哈希计算与 `csrf` 的轻量队列摘要）；监看端探活自动比对配置哈希防止端口误认，服务端缓存 `(port, csrf)` 并在遇到 `403`（含首次提交中途令牌轮换）时自动重取一次新令牌，保留向旧端点的 `404` 兼容回退。
2. **重复子进程消除、并发归并与防旧缓存加固**（`review_ui_assets/server.py`、`monitor/monitor-review-center.js`、`monitor/monitor_core/modules/overview.py`）：`Center.detail(task_id)` 消除重复 `workflow_views(task_id)` 调用；前端 `refresh()` 将最新 `state` 直接传入 `refreshBadge(next)` 消除同轮双拉；服务端对并发同键只读请求做单飞归并，总览快照将跨服务 HTTP 等待移出 `Monitor.lock` 并保证异常传播与连接自动关闭；`workflow_views(None)` 签名覆盖配置、发布索引、数据库与 `-wal` `lstat`、`PRAGMA data_version`、事件表/约束暂挂表/审核表统计、`memory-outbox` 目录及条目、候选文件与草稿路径，且仅在查询前后签名 `sig[:-1] == post_sig[:-1]` 完全一致时写入缓存，闭合查询中途并发落库的旧投影窗口。

## 第三阶段：CLI 延迟加载与热点路径单遍聚合

1. **CLI 按需延迟加载**（`src/xiaoba_agentos/cli.py`）：基于 PEP 562 模块 `__getattr__` 对 31 个重型业务子模块与符号按需导入，写入模块字典以保持 `unittest.mock.patch` 兼容，缩短短命令冷启动耗时。
2. **发布清单校验哈希复用与热点单遍聚合**（`release.py`、`reuse_scores.py`、`workday_ledger.py`）：`release.py` 保持仅依赖标准库与 `.config` 的独立打包边界，采用 `hashlib.file_digest` 并对已核验不可变 `release_dir/agentos` 复用 `FILES.sha256` 条目（同时继续独立校验可变 `config.project_dir`）；`reuse_scores.snapshot_tx` 单遍同时聚合复用分与引用次数；`workday_ledger` 仅扫描 10 类台账相关事件并以单遍日期计数加前缀和统计跨日未结任务。

## 发版分档与新增回归测试

- 本版涉及核心运行代码、CLI 与监看后端/前端脚本，数据库结构版本维持 7 且 `tests/fixtures/schema_fingerprint.json` 不变，由前驱 v1.6.43 分档工具定为**常规档**，进入 Agent 池两个独立审查节点双审验收并完成四套并行回归测试（最终验收结论以独立双审记录与正式包凭据为准）。
- 新增回归测试 ← 踩坑 2026-12-25：
  - `tests/test_astra_read_snapshot_safety.py`：验证单事务验链复用、500 项队列投影逐字节等价、同连接写后自动失效、损坏事件链 fail-closed 与 `cli.py` 全部 31 项延迟导出符号完整可解析。
  - `tests/test_astra_portal_cache_invalidation.py`：验证 `/api/health` 与 `/api/summary` 不泄露 `csrf`、配置漂移与数据库替换探测失败、候选正文/事件链/`memory-outbox`/审核表变更即时失效缓存、查询中途并发写入不落旧缓存及详情读取单次视图计算。
  - `monitor/tests/test_astra_monitor_perf_contracts.py`：验证探活配置指纹核对防端口误认、`403`（含冷启动首次提交）令牌单次刷新、并发请求单飞归并、总览锁外 HTTP 等待不阻塞并发调用及 `knowlp_telemetry` 按文件元数据缓存与即时失效。

## 安装范围

- 数据库结构仍为 7，`SQLite synchronous=FULL` 与 `_secure_permissions()` 不变，四个历史部署步骤不变，前驱严格绑定线上 v1.6.43 源码清单。
- 20 个受管界面文件中更新 `monitor_overview.py`、`monitor_review.py`、`workflow_query.py`、`server.py` 与 `monitor-review-center.js` 共 5 项；`xiaoba-monitor.html` 与导演台 `director.html` 相对 v1.6.43 无变化，`monitor/monitor_core/lifecycle.py` 维持冻结未改动。
- 8 项工具（ElevenLabs、OriginCut、OriginCut小八记忆、motion-explainer、密钥、框选目标视频稳像、治理、达芬奇）与深色浮光主题继续按用户确认延期/另案。模型和认证配置不变。
