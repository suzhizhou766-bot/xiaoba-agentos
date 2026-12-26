# v2.0.3 运维

### 术语消歧对照表（W4-O1 / W4-O2）
| 术语/字段 | 含义 | 不要混淆成 |
|---|---|---|
| `review --stage initial`（旧名 `delivery` 100% 兼容） | **经验初审**：用户把待沉淀经验送去隔离验证前的第一关 | `task-delivery` / `memory-delivery-record`（真实任务的用户成品交付事件） |
| `formal_reuse_score`（事件账本 `memory.reuse_scored` 投影） | **正式经验复用永久总分**：仅在用户明确交付且结论引用源经验时记账 | `legacy_reuse_count`（旧表 `memory_candidates.reuse_count` 历史列，仅作历史兼容展示） |
| `xiaoba --help` 4 组命令导航 | 按「日常 8 命令 / 经验裁决与记忆 / 内部维护与发版 / 已退役占位」分组 | 不会改变任何既有子命令名称 |

```sh
XIAOBA="$HOME/.agents/skills/xiaoba-agentos/scripts/xiaoba"
"$XIAOBA" doctor --json
"$XIAOBA" status --json --limit 10
"$XIAOBA" session-start
"$XIAOBA" review-list --stage all
```

上班不发真实探针，只做本地检查：节点是否开启、测试资格是否有效、入口是否还在。节点要真实连通时，由用户在页面手动测试运行。只读检查不创建任务。Worker 身份为小八 AgentOS Runner；沙箱禁止 kill(pid,0) 时可能误报 alive=false，需授权只读进程确认，不盲目重启。

v1.6.9（卡 51）已移除 `recovery.probe_on_session_start` 及 doctor 的
`requires_session_start_probe` 字段。旧配置残留该键也不触发模型调用；上班只做上述本地检查。

### 干活分与价值分（卡 51，2026-11-08 用户补定）

干活分在任务结算时自动记，不等待用户说“交付”，也不调用
`experience_loop.record_delivery()`。宿主绑定回执结算、普通 Worker、审计结算、
终态失败与用户放弃/取消共用事务内记分入口：被接收的节点回执且任务完成记 1，
失败、超时、拒收或放弃记 0；宿主自身、健康探针和测试任务不记分。
账本按任务＋节点＋实际执行角色去重，使用派单时的配置模型；`both` 是可用角色范围，
不会成为第三种计分角色。用户事后要求修改不扣分。

周分按 Asia/Shanghai 周一至周日汇总，只记本周分、任务样本数和成功率，
不设 Agent 永久总分、不计资源投入。原手动接口可按当前修订号更正自动评分，
多角色任务须明确 `review` 或 `collaborate`，更正不产生第二个样本或改换周桶。
旧外部工作回执的手动核验接口保持兼容。

自动选择两位同角色节点时，先按用户授权、开启、测试资格、作者/执行者排除和入口＋模型
独立性筛选。第一位按该角色本周分择优；第二位优先给近四个自然周（本周及前三周）
记分少于三次的节点，按最近一次同角色派单时间从早到晚轮换；没有这样的独立可用节点时
也按周分选。旧 `dsh`/`peer` 仅兼容读取，不限定厂商，不补固定默认审查员。

新经验的价值分与干活分分开。审查员提供 0–10 分和重复经验标识，系统按均分 ≥6
进入初审；均分 <6 丢弃，仅留候选摘要与各方分数；最高最低差 ≥4 或已有经验重复时
直接进入用户初审，并携带分歧/重复依据。该判断不批准任何经验，不改变用户初审、
终审及真实隔离验证门禁；已初审通过的复验仍走原验证流程。历史未分类任务沿用旧协议。

### 正式经验复用分（v1.6.9 卡 52）

复用分与新经验两轮复验、Agent干活分分别记账。只检索或阅读不计分；用户明确
“交付”后，本任务结论 `tasks.result` 确实引用源经验ID或笔记名，才结算。
宿主本地任务也须有对应任务行与结论；缺失时只记跳过事件，交付照常。

`memory-application-record --receipt FILE` 也可登记当前 `published` 正式经验。
原有 `real_task`、`artifact`、应用位置、步骤、偏离与执行证据字段仍必填；
`candidate_id` 为源经验ID，`candidate_sha256` 为**发布笔记当前字节的SHA-256**
（检索命中的 `source_sha256`），正式复用不要求 `delivery_review_id`，不走初审候选
或试验轮次。应用登记校验版本与证据，不计分、不修改源状态。
正式笔记登记和检索均以1,000,000字节为体积上限（不是1 MiB），超限明确拒绝登记。
交付分类只采信登记时服务端写入的 `formal_reuse`；登记时是新候选的应用，后来即使
已发布，仍回写原候选的 `memory.delivery_attached`，不在交付时按当前状态重新归类。
正式应用从新候选验证包、试验绑定、终审绑定中排除；直接拿正式应用挂接新候选验证
会明确拒绝，复用改动终审仍留给卡52b。

应用记录须明确填写，系统不会从自由文本猜测是否“原样”：

```json
"reuse_assessment": {
  "outcome": "unchanged",
  "changed": "",
  "added": "",
  "discarded": ""
}
```

`outcome` 取 `unchanged`（原样好用）、`modified`（改过）、`inapplicable`
（不适用）。后两种必须在 changed／added／discarded 至少一项说明改动、补充或
摒弃，其余可空；unchanged 三项须空。缺项或相互矛盾时不猜分，记跳过事件。
`memory-delivery-record --user-decision --receipt FILE`（以及新版 `task-delivery --user-decision --receipt FILE`、`intake '交付'|'撤回验收' --user-decision --message-id ... --delivery-receipt FILE`）均须显式传入必填无值布尔声明 `--user-decision`（缺少时 CLI fail-closed 拒绝，`accept`/`withdraw` 由消息或回执 `decision` 区分），并绑定该应用的任务、成品版本和用户交付记录。

同任务同经验永久只结算一次，重新发送消息、交付新成品版本、撤回再交付均不重复加分。
原样好用记1；改过或不适用记0；同任务同成品对同一来源有多份应用记录时，必须全部
有效，任一记录改过或不适用即记0。没有交付不计分、不扣分。

`memory.reuse_scored` 在交付事务中记录源ID／发布版本、真实任务、应用ID、交付事件ID、
0或1及 `used_at`。`reuse_scores.projection_tx` 从SQLite专用结算事件投影永久总分与
`last_used_at`，0分的有效应用也更新最后使用时间；不新增表／列，不从Markdown台账
反查，不把旧 `reuse_count`、`successful_reuse_count`、`last_validated_at` 冒充新账。
交付先无条件检查事件链；accept 时所有应用（包括正式复用）均重新校验成品及执行
证据。坏链或交付证据漂移拒绝交付，且不写交付、计分或跳过事件；消息重放也不能绕过
链门禁。用户来源、应用／成品版本、交付记录及新候选验证门禁继续保留。
交付本身有效后，每个来源用保存点包住记分及改动事件：记分前提缺失、源正式笔记版本
漂移、记分阶段复验发现漂移等记 `memory.reuse_scoring_skipped`，回滚该来源部分记分，
交付继续，其它有效来源照常计分。该容忍仅属于记分环节，不豁免交付门禁。
历史 `memory.reuse_scored` 的业务 payload 畸形或绑定不匹配时，投影按条隔离该事件，
其它有效正式来源仍照常计分；有效交付照常记录。doctor 的 `reuse_scores` 返回
ok=false 和 problems，warnings 明示“复用分历史事件异常，单条坏payload已隔离”。
这项逐条隔离不豁免事件链检查：事件链本身损坏仍按 B20 停止双 Agent 派活。doctor
报告不代替事件链检查，也不另行改变 doctor 的就绪判定。

0分同时追加一次 `memory.reuse_revision_requested`，保留源ID／版本、任务、应用ID与
改动／补充／摒弃。**本卡不送终审队列，不改正式经验状态**；卡52b再实现独立复用
改动终审、审查证据和新版本发布。历史待复验／退役来源保持原状，不因其它任务成功
而恢复。正式经验不再参与旧成功计数、自动隔离、失败降级或阈值退役；新候选自身的
驳回、两轮验证以及用户对历史待复验经验的显式裁决不变。
正式来源的旧 `memory.reuse_uncited` 留痕已停用；命中追踪行仍可保持 pending，
不代表实际使用。引用判断与记分／跳过结论看交付后的专用复用事件；非正式来源的
旧 uncited 路径保留。

检索先由KnowLP按相关性提供有限匹配池，再对校验通过的匹配按永久复用分降序排序；
默认主名额6条（沿用 `knowlp_limit`），另追加最多1条匹配的低分／新正式经验，不替换
主名额。同分沿用相关性顺序；留位从主名额以外选分数最低者，同分也沿用相关性。
默认最多读取相关池24条（主名额的4倍），不逐条读全库，重复来源不占多个名额。
新分账不可用时保留检索可用性，按0分及相关性返回并在 `score_problems` 中说明。
命中附带 `reuse_score`、`last_used_at`；检索本身不修改分数或最后使用时间。
14天未用计时及提交不在本卡范围。
复查发现5（检索热路径全量校验事件链、扫描计分事件）的实现本轮不改；索引或物化账本
等性能处置留给卡52b／恢复发版时评估，本轮不加索引或其它结构。

正式变更：冻结候选源码 → 重建技能/知识/源码清单 → 单元测试、单根Vault和KnowLP检查 → 临时 runtime/index 的生产模式双Agent验收 → 验证验收与同源哈希绑定 → 暂停Worker → 发布及入口切换 → 重载Worker → doctor/status/索引复验。不跨版本迁移授权结论。备份仅在用户直接、明确要求时执行；发布授权不包含备份授权，未经明确授权应跳过内置备份步骤。详见 `docs/USER_RULES.md`。

回滚使用已存在且经验证的发布内容，或用户明确要求创建的可用备份，恢复运行源码、release index、Vault、KnowLP及skill入口，再重启Worker、验证指纹；不得为回滚自行新建备份。任务数据库不回退到旧快照，避免丢失新审计记录。历史目录不参与当前检索。

`session-close` 不是批准。`review-list`/`review` 保留同哈希双审；未批准候选继续私有保留。禁止无任务ID批量发布。

## 现行运维要点

- Worker 服务运行的是不可变发布内的代码。提升新版本后必须重装或重启 Worker 服务，否则进程仍在旧发布上运行。
- 切换成功后会把新发布目录封成只读（文件 0444，可执行文件与目录 0555），结果记在切换返回的 `release_sealed` 里；封不上只报告，不退回已成功的切换。`doctor` 的 `release_read_only` 只报告当前发布目录是否仍是只读，不影响 `ok`。不要手工在发布目录里以会写字节码缓存的方式运行或导入 Python：多出一个字节码缓存文件就会让入口的发布校验失败，小八拒绝运行（v1.6.5 起把发布目录封成只读，正是为了防这一件事）。Worker 服务照常运行发布内的代码，它以不写字节码的方式启动，不受影响。
- 裁决后端由小八监看中心（`http://127.0.0.1:8799/`，「裁决中心」标签）按需拉起并看护：监看中心开启时运行，关闭时一并停止，没有独立网页，原 `127.0.0.1:8797` 地址与 `com.xiaoba.review-center` LaunchAgent 已停用。监看中心没开时不能在浏览器里裁决，待审队列也不会同步到第二大脑；重新开启后补同步。CLI 的 `review-list`/`review` 不受影响。
- 裁决后端必须与 Worker 使用同一份 `XIAOBA_CONFIG`。监看中心默认读取 Worker LaunchAgent 里的配置路径；裁决后端运行时把自己实际使用的配置记录在 `<runtime_dir>/review-center/backend-state.json`，`doctor` 的 `config_consistency` 据此把它列为 `review_backend` 一并比对：内容不一致判失败，路径不同但内容相同给警告。后端没在运行（或记录已过期）时跳过，不算失败。旧的 `com.xiaoba.review-center` LaunchAgent 若被重新启用，仍按原规则比对。
- 裁决中心列表的序号角标（v1.6.9 卡 47）：序号是该条在**全部待审队列**里的位置，后端按登记时间排序；页面搜索或过滤时不重排、序号不变；某条被处理离开队列后，剩下的条目按新队列重新编号。序号只取完整队列快照，不是搜索结果的下标。
- **已退回的条目不能重复退回**：`revision_requested` 的条目仍留在待审队列里，列表和详情显示「已退回，等作者修改」及上次退回时间、上次意见；「需要修改」按钮置灰并写明「正文未改动，不能重复退回」，**驳回仍可点**，批准路径不变。后端在该条候选正文哈希与上次退回相同时，再提交「需要修改」返回 `already_revision_requested`（带上一次退回时间和意见），不新增裁决、不新增审计记录；作者改过正文（候选正文哈希变化）后再退回照常写入。
- `intake --submit` 返回 `blocked_local_health` 时任务未入队，按 `blockers` 处理后重新提交。
- `install-service` 不会自行备份（v1.6.5 起）：服务配置的原内容只留在内存里，安装失败时写回并重启原服务（按 launchctl 的实际结果报告，重启失败会写明）；数据库已是当前结构时不碰；只有数据库确实需要迁移时，命令会停下说明，用户明确同意备份后再加 `--backup-database` 重跑。安装中途失败时，错误信息会写明是否创建过数据库备份，没有创建就明说“本次未创建数据库备份”，不会误报“已恢复备份”；回滚留下的失败副本位置、以及旧 Runner 留在了哪里，也会写进错误信息。重建 Runner 时被替换下来的旧 Runner 移进废纸篓（可恢复），不再留在 `.runtime/backups/runner/`；移不进废纸篓时（比如废纸篓目录不可用），旧 Runner 会留在运行目录里，命令结果会写明它的位置并提示用户处理，绝不会悄悄删掉。`agent-enable` / `agent-disable` 也不再复制配置文件，新配置先写临时文件再整体替换。日志轮转与安装失败的新配置文件仍移到 `.runtime/backups/` 下（是移动现有文件，不是复制备份）。
- 策略进化已于 2026-10-11 退役（v1.6.4 起代码移除）：`evolve`、`eval`、`replay`、`regression`、`judge-baseline`、`promote`、`rollback` 七个命令只打印“已退役”并以 2 退出，什么都不做；`status` 不再有 `active_strategy`。原 24 个评估用例改为离线测试 `tests/test_offline_judge_cases.py`，每次全量测试都跑。数据库里的 6 张策略表只读保留，不要手动删除，删了旧版就无法退回。
- 宿主撰写候选使用 `memory-candidate-create --title … --body-file …`，不要直接写数据库。
- AGY 路由采用 `selection=configured_model`，并写明 `model`（用户 2026-11-01 定：配置里的模型就是实际使用的模型）；不读取 agy CLI 设置文件，也不读取或启动 Antigravity 桌面。旧写法仍可加载，但新版调用 AGY 时被拒。线上指定的 `local_account` 旧路由由切换编号步骤 `0005-agy-configured-model` 迁为 `Gemini 3.8 Flash (High)` 新写法，切换后不用再改路由；现场与步骤声明不同则预检拒绝。切换前由用户将 `integrations.agy_command` 和 `paths.agy_command` 两处都改为 `/Users/suzhizhou/.local/bin/agy`，详见发布说明第五十八节。
- 详见 `docs/AGY_DESKTOP_FOLLOW.md`（后台模型选择边界）与 `docs/RELEASE_V1.6.5.md` 第十四节。
- 切换（`switch_release.py`）前的两项检查（v1.6.5 起，见发布说明第三十八、四十、四十一节）：旧版本 doctor 只允许因“后台线路就绪”（`local_cli_routes`）不通过——报告须明确 `ok` 为假、`paths` 非空且全部为真、线路检查（`local_cli_routes`）明确不通过、其它各判定检查都在且明确通过（`ok` 为 true）；doctor 通过时票据也记下不参与判定的失败项——失败原文写进切换票据，其它任何情况照旧拒绝；退回后读回旧版用同一条规则；切换后读回时新版本 doctor 必须完全通过，否则自动退回。队列里从没被领过的 pending 任务（attempts=0、没有租约）可以留到切换后由新版本处理；运行中、重试中、冻结、可恢复的任务和任何未释放的租约照旧挡住切换。

## Agent 池

谁审查、谁协作由用户在池里建节点，角色是审查、协作、两者。没有默认审查节点。配置模板不带默认节点。旧配置里的线路名字仍能加载，只作历史资料，不参与派活，切换时也不会自动建成节点。doctor 的 ok 只表示本地完整性；审查节点不足单独报告，不让 ok 变假。要审查的任务在节点够两份独立结论之前不入队。被冻结的任务仍须用户显式恢复。
- 节点的掉线时限写在节点资料里，缺省 300 秒，是连续无进展窗口。人工转交和 tmux 等待不按掉线计。历史任务里的 `standby.substituted` 事件仍能读出，新任务不再按固定后台补位。
- `doctor` 的 ok 只看本地完整性。审查节点不足写在单独的 `review_nodes` 里，不把 ok 打成假。

## 生产入口与宿主回执

原生 CLI 的 `submit --no-review` 创建工作任务。宿主身份用 `--host-id / --host-entry / --host-model` 指定；这三项只标识宿主，不能声明“没干活”。

实际参与者通过 `task-work-record TASK --actor-id ID --role author|executor|collaborator` 追加记录，不能撤销。页面对已有原生任务调用 `/api/agent-pool/work` 时自动记协作参与者和 agent_runs；Worker 的协作任务则从 workflow 与 agent_runs 取参与者。

产物送审使用 `submit "审查说明" --work-task WORK_TASK --memory-kind audit`，指定补票宿主时加上述三个宿主参数。Worker 从来源任务、作者记录和实际执行记录推导排除名单，提交方不能传一个空名单覆盖它们；已有 collaborate-review 的工作关联使用同一排除规则，页面送审读取候选自己的作者和来源任务记录。

### 任务材料

无人值守节点读不到工作区外的文件，**任务材料必须显式声明**：`submit ... --material /absolute/path`（可重复；文件或目录都行），语义与 `collaborate-review --artifact` 一致——提交时冻结绝对路径和 SHA-256，派活前把材料复制进节点工作区的 `任务记录/<记录>/材料/`（副本只读），派工卡列出本地路径并写明“只读这里列出的材料”，节点只读这些副本。接入口任务卡 `evidence_refs` 里的绝对路径引用同理自动当文件材料；`test://`、`task:` 这类标签引用不是文件，不进材料。**未声明的工作区外路径会被拒绝**：权限系统拒绝读文件或跑命令时归为 `permission_denied`（提示：把文件作为材料提交，或走 tmux 在场通道），不返回原始输出。材料在冻结后被改动、含符号链接、超过上限（10000 个文件、200 MB）或属于凭据类文件时，拒绝派活并写明原因，不静默跳过、不替换。凭据类文件名仍一律拒绝；所有可检查的文本，包括源码和差异文件，都拦截高置信凭据形态，且文档、配置继续接受原有的额外敏感内容检查。命中只提示改用不含凭据的材料，不回显路径或内容。源码里的字段名、技术说明和一般占位符不因此被当作凭据；若测试夹具使用了与真实凭据难以区分的值，请先在本地换成明确占位符，再冻结材料。已检查的字节须与声明及最终只读副本的 SHA-256 一致。图片等非源码二进制材料保留现有派发规则，仅做文件名、大小和完整性检查，不解包、不 OCR，不能据此认定二进制材料不含敏感信息。被小八自己结束的进程（SIGTERM、SIGKILL）单独归类为“调用被结束”，不显示成“被系统拒绝执行”。

目录材料在冻结和派发时都排除 Git 元数据：不读取、不复制 `.git` 目录或 worktree/submodule 的 `.git` 普通指针文件，也不允许把元数据路径单独声明为材料。普通目录的材料摘要不变；已冻结的旧 worktree 材料若把指针文件算入摘要，会以 SHA-256 不符停止，需重新声明并提交，不会自动更改旧任务。

### 宿主结算

一个池节点完成后，任务保持 pending，`last_error` 标明 `awaiting_host`；后续轮询不重跑该节点、不增加 attempts。宿主提交实际回执：

```sh
xiaoba task-host-complete TASK_ID --receipt /absolute/path/host-receipt.json
```

旧任务没有宿主身份时，先用 `task-host-bind TASK_ID --host-id ID --host-entry ENTRY --host-model MODEL` 追加不可覆盖的身份审计记录，不改冻结题面。身份绑定不声明“没干活”，资格仍按实际参与记录判断。

审查回执的字段如下，TASK、HASH、HOST、时间戳按实际填写，内容必须由指定宿主实际审查产生：

```json
{
  "receipt_id": "stable-receipt-id",
  "task_id": "TASK",
  "snapshot_sha256": "HASH",
  "reviewer_id": "HOST",
  "verdict": "PASS",
  "findings": "实际审查结论与理由",
  "evidence_refs": ["task:TASK"],
  "review_type": "new_experience",
  "score": 8,
  "applicability": "适用条件和限制",
  "duplicate_of": null,
  "started_at": 1793500000,
  "finished_at": 1793500010
}
```

证据引用只接受当前冻结任务或其明确关联工作任务的 `task:ID`。`review_type` 可取 new_experience、revalidation、reuse_change。系统校验身份、任务摘要、正文 B19、证据、评分、适用条件、时间和池节点执行收据，校验不通过不结算。

合格的 FAIL、NEEDS_INFO 也照样结算为 completed：宿主的结论要留下来，不因为没通过就丢掉，也不伪造成 PASS。verdict 同时写进任务来源记录（`provenance_json` 的 `verdict`）和结果第一行（`宿主审查结论：FAIL（未通过）`、`宿主审查结论：NEEDS_INFO（未通过，需补资料）`），所以 `status` 和 Agent 池页面都看得出这一票没通过。宿主是作者或执行者时拒绝审查；全部池审查员不可用时，只有用户明确选择的 `--user-chose-host` 才走宿主兜底，结果标“无独立审查”，普通补票不加这个标记。

无需审查的任务使用同一入口，JSON 只需 task_id、snapshot_sha256、reviewer_id、result，result 是宿主实际结果，不加结论抬头。接收回执、最终结果和完成事件在同一事务写入；相同回执可重放、不重复结算，不同回执拒绝覆盖。这里不批准或发布经验，也不调用确定性裁判。

### 发布验收的宿主补票

软件发版门禁至少要 2 份合格结论，可以是“1 份池节点 ＋ 1 份宿主”。门禁函数 `release_acceptance` 一直认这种组合，v1.6.9 起构包从验收数据库取证也照这个收（此前只认两个池节点，宿主结算的任务直接报错）。

**什么时候可以补。** 验收任务由 `task-host-complete` 结算（`provenance_json.kind` 是 `host_review`）、宿主这一票结论是 PASS、任务里至少有 1 份池节点结论时，才谈得上补票。至少 1 份来自池节点、入口程序与模型彼此独立、不恢复固定后台名字和备用补位这几条一条没放宽；两票都是宿主直接拒收。

**怎么补。** 提交验收任务时就声明来源工作任务：

```sh
xiaoba submit "验收说明" --memory-kind audit --work-task WORK_TASK \
  --host-id ID --host-entry ENTRY --host-model MODEL
```

这次发版确实没有来源工作任务时，用 `--no-work-task` 明确写明没有。两个都不写，构包看不出谁干过活，拒收。工作做完按上一节的回执格式 `task-host-complete TASK_ID --receipt /absolute/path/host-receipt.json` 结算。

宿主这一票的回执正文、回执哈希、`host_id`、`verdict`、`pool_run_ids` 只从 `host.receipt_accepted` 结算记录读；模型取自冻结题面里登记的宿主信息，冻结题面由回执里的 `snapshot_sha256` 绑定。手写进证据 JSON 的结论不算。

**什么情况会被拒（原因各不相同）。**

- 两票都是宿主：`至少 1 份结论来自池节点，不能两票都是宿主`。
- 宿主是这次的作者或执行者（作者和执行者从声明的来源工作任务的参与记录查，不看宿主自述）：`宿主是作者或执行者，不能计票`。
- 宿主票没绑同一份冻结题面和源码清单：`宿主回执没有绑定同一份冻结题面与源码清单`。
- 宿主结论是 FAIL 或 NEEDS_INFO：`宿主结论是 FAIL，不能算通过，构包拒收`（结论照实留在库里，不改写成 PASS）。
- 池节点那一票不是恰好一处 `FINAL_ACCEPTANCE: PASS`（写的是 FAIL、NEEDS_INFO，或 PASS 和 FAIL 都出现）：`池节点结论 … 不是 FINAL_ACCEPTANCE: PASS，宿主补票不能替它算通过，构包拒收`。规则和两个池节点的路径相同。
- 验收任务没有声明来源工作任务：`验收任务没有声明来源工作任务…`。
- 池节点那一票的完整回执（页眉和正文）缺审查结论字段、结论自相矛盾、不在这个任务的运行记录里、或节点没开启／没测试通过：分别拒收并写明是哪一份。

文件回执的审查结论、证据引用、审查类型、评分、适用条件和重复经验随正文一起保留在运行的 `output` 中，宿主补票、干活分和构包读取同一份内容。结论只写在派工卡规定的页眉即可；页眉与正文的结论矛盾时拒收。构包仍要求正文恰好一处 `FINAL_ACCEPTANCE: PASS`，不会用页眉 PASS 自动补写。旧运行中已丢失的页眉不会自动回填。

等宿主补票期间对池节点点一次“测试运行”不影响已经跑完的这一票：复用按本任务审查用途的那次运行（run_id）取，测试运行和其他用途的运行不参与，也不会让节点重新派活、不增加 `agent_runs` 预算。

### 工作区、资格与队列

- Agent 工作区根目录沿用 run.py 的 `--agent-workspace-root`，通过同一数据库的 `agent_pool.workspace_bound` 审计事件绑定；Worker、ReviewStore 与页面适配器共享该路径，不增加配置字段。重启沿用原绑定；传入不同根目录拒绝启动，不复制或搬迁既有材料。未绑定且没有有效测试资格的真实节点不派活；tmux 在场通道是例外，它只协作，不进审查和独立性计票。
- 页面和 Worker 共用 `node_runtime.readiness`，比较 spec_digest、runner_digest、证据摘要与测试完成事件。适配器更新后须重测，不发模型探针。RELEASE.json 的节点证据只保留 node_id、enabled、test_passed、independence。
- Worker 扫描全部到期任务，跳过等宿主或当前节点不足的任务，不领租约、不耗次数；跳过原因写入 `last_error` 和去重审计事件，Agent 池管理页的“待处理任务”显示这些记录。

- 后台队列只占用实际支持后台调度接口的席位，不把仅能做资源审查或人工接力的节点算进去。新派工按最终席位核验冻结的知识来源；发现历史内容缺可信引用、被编辑或不再活动时，停止新派工，按提示核对并重新提交，不替换旧快照。

## 冻结任务恢复操作

- 监看中心按冻结状态分页显示任务，包含超出近期状态样本的旧任务；只读 CLI 对应 `xiaoba task-frozen-list`。两个页面请求之间状态可能变化，恢复和放弃仍会重新核对本条任务状态与冻结哈希。
- 自动修复通道退役后不再有后台自修：`status`/`doctor` 里出现的历史修复记录只供审计，Worker 不租它们，也不计为可运行任务。探测失败后不得**自动**再探测，也不得让同伴去诊断失败方；探测失败只记健康状态。
- 重探通过只把后台健康改为合格，不等于任务解冻。看到 `frozen_paused` 时向用户报告并等待决定，不代替用户执行恢复，也不静默更换模型或上游。
- 恢复命令 `task-resume TASK_ID --freeze-hash HASH`；遗留的 `resume_ready` 任务同样只有用户显式恢复才推进。恢复前复核冻结哈希和成功侧执行回执；节点级故障的失败侧，还须有冻结后通过的重测证据。缺少适用证据就停止并说明缺口。两种入口都只补跑失败侧。“重新测试通过”指用户在 Agent 池给这个节点点“测试运行”并通过；上班（`session-start`）不再发真实探针，不能代替它，系统也不会自动补测。
- 放弃命令 `task-abandon TASK_ID --freeze-hash HASH`：冻结任务不打算再跑时用，任务结束为 `failed`，冻结记录、已有结论和回执都保留，事件记 `task.abandoned`；监看中心的冻结任务卡上有同样的“放弃”按钮。取消命令 `task-cancel TASK_ID` 只取消还在排队、没有开始的任务（`pending`、`retry`），正在跑的不取消，事件记 `task.cancelled`。
- 冻结回执明确是任务材料、有效的“受阻”结论或席位与上下文已变化时，单纯重测节点不能修复它。恢复仍先核对冻结快照和成功侧回执；需要改材料或知识来源时按提示重新提交。混合故障里如果某节点确有故障，仍按该节点的复测规则。
- 外部故障与单轮输出上限是两件事，分开处理：账户额度、限流、超时、网络、容量属外部故障，按后台级阻断处理，允许有限次数有界退避重试；认证失败同属外部故障但不可重试，只报告、等用户处理；单轮输出预算耗尽的任务属任务级失败，手动恢复返回拆分提醒，按提醒把任务拆小后重新提交，不原样重发（重发只会再撞同一个上限）。
- 以上操作都不创建备份；需要备份仍按本文的备份授权规则，由用户直接、明确要求。

## 失败恢复保留物（v1.6.2）

失败恢复只保留已认领原对象，不复制为备份；不自动清理、过期删除或进入检索。doctor与session-start显示待人工核对提醒，普通待核对不阻断接单、版本切换或新经验发布；真实发布门禁及索引错误仍按原规则拒绝。

用 xiaoba memory-retained-list 列出位置、身份与异常，重启后仍可查。用户亲自核对后逐个运行 xiaoba memory-retained-resolve ABSOLUTE_PATH --trash 移入废纸篓，或确已手动删除后运行 --confirm-deleted。两选一，无批量/自动清理。无身份的旧记录须先从清单核对并给出 --expect-dev DEV --expect-ino INO，不凭文件名盲目处理。失败按返回的实际位置、原因与重试条件处理；误捕获对象按清单人工核对。详见 docs/MEMORY_RECOVERY.md。

## 历史驳回归档的只读核对

用 `xiaoba memory-rejected-archive --list --limit 20` 查看线索；若回执有 `next_after_rowid`，把该值传给 `--after-rowid` 继续，即使当前页没有条目。查看某条任务的核对单可用 `xiaoba memory-rejected-archive TASK_ID --plan`。列表不读取笔记正文。核对单只确认当前各对象的状态和摘要，不证明旧归档就是当年发布的原件；没有可信的发布时完整摘要时，不移动、覆盖、删除或重做裁决。

## 第二大脑里的内容卡片

技能卡与价值文件索引这 9 篇笔记不随发布生成。技能索引或价值文件索引变化后运行 `xiaoba content-notes-sync`；只想检查用 `--verify`。方法与知识、工作流、资产与索引、能力与技能四个分支下的其它笔记归笔记库，直接修改即可，改完按 AGENTS.md 的命令重建并校验笔记索引。详见 `docs/RELEASE_V1.6.0.md`。

## 技能与价值文件

技能在 `私人助理/skills/`，价值文件索引在 `私人助理/系统/价值文件索引/`，都不随发布。改技能不就地改：把技能目录拷到别处当草稿，在草稿里改；`xiaoba skill-review-prompt <技能名> --draft <草稿目录>` 生成审查说明，`xiaoba submit` 提交，两个后台通过后 `xiaoba skill-publish <技能名> --draft <草稿目录> --review-task <任务编号>`。改价值文件：`xiaoba knowledge-index-rebuild`。手改索引没用，运行时会核对每个技能的来历（发布基线或审查任务）。详见 `docs/RELEASE_V1.6.1.md`。


新增经验分类与受控验证的运行契约及验收条件见 docs/EXPERIENCE_TRIALS.md；技术审计仅结算审计回执，方法必须真实新执行与独立双审后用户终审。历史候选不批量迁移。

## 节点测试期限与失败诊断（v1.6.9 卡 43）

- **两种时限**：任务连续无进展掉线时限留空时为 300 秒。实际节点测活留空时为 90 秒，填写后使用该值（`no_progress_seconds`），测活上限为 300 秒。上班打卡读取已有测活资格。所有 CLI 类型（含 AGY 交互与 AGY CLI 两种）使用同一测活时限计算函数。掉线时限在 Agent 池节点设置里修改。
- **审查节点统计**：`doctor` 与上班报告的 `review_nodes.pool_ready_node_count` 和 `pool_ready_nodes` 描述已具备审查资格的池内节点，包含可能共享入口和模型的节点。`selected_pool_vote_count` 是本次体检选择的池内席位数，最多为 2，旧字段 `count` 同义。独立双审是否可用看 `enough`。
- **错误尾部在哪看**：节点测试失败时，测试记录新增 `error_tail`：stderr 最后 2 KB 经 `_redact_error` 脱敏后的文字；stderr 为空时取 stdout 最后 2 KB 中不是结构化事件（不能解析成 JSON 的行）的文字，同样脱敏。Agent 池节点卡片显示“错误尾部（已脱敏 · 仅末段）”；`doctor` 结果的 `review_node_error_tails` 列出同样的内容。原始 stdout 不保存、不落盘。
- **失败分类只看诊断文字**：分类匹配只读 stderr 全文，加上 stdout 最后 4 KB 里不是结构化事件的文字；读过的源码、工具结果都在结构化事件里，不参与匹配。`call_terminated`、`permission_denied` 的判定顺序不变，既有分类测试全部照旧。

## 内置 WorkBuddy 引擎退役（v1.6.9 卡 45）

- **退役了什么**：Agent 池的 `workbuddy` 类型（WorkBuddy 桌面附带的内置精简引擎，原生 `--serve` + ACP HTTP/SSE、事件流上限 1 MiB）不再维护。`resource_workbuddy.py`、`workbuddy_login.py` 已移出仓库（移入私人助理 `_待删/内置WorkBuddy引擎-20261106`，由用户清空）；`RESOURCES` 表、身份摘要名单、登录提示、类型推断里的对应分支一并清掉。CodeBuddy CLI（`codebuddy` 类型，入口 `~/.local/bin/codebuddy`）不受影响，调用方式、参数与行为与改动前一致。
- **新建节点**：Agent 池页面类型下拉和接口都不再提供 `workbuddy`，提交会被拒绝并给出迁移办法。`workbuddy` 仍留在类型清单里，只用于识别旧数据，不当作可选项。
- **已有旧节点**：数据不动、类型不自动改。测试运行与派活直接返回错误码 `engine_retired`（HTTP 400 的 `error` 文本带迁移提示），不起进程、不写测试记录、不动 `revision`；`doctor` 在 `warnings` 里按现有警告格式列出这些节点（不参与 `ok`），Agent 池节点卡片也标出退役。
- **迁移办法**：编辑该节点，把类型改成 WorkBuddy CLI（CodeBuddy），入口填本机 `codebuddy` 的可执行路径，模型按需填写，再点测试运行。旧节点改名称、掉线时限等其它字段仍可编辑。
- **入口名 `codebuddy` 的推断**：v1.6.9 起入口名 `codebuddy` 判成 `codebuddy` 类型（原来归到 `workbuddy`）；判独立仍把两类算同一个来源，`workbuddy` 只由显式类型或 `workbuddy` 入口名留给旧节点。线上 v1.6.7 池的 CodeBuddy 节点已显式存 `agent_type=codebuddy`，切换后行为不变；线上池只读盘点（2026-11-06）没有 `workbuddy` 类型节点，不需要迁移。
- **ACP**：Agent 池退役内置引擎后就没有 ACP 通道了，ACP 另走卡 48 实测。`implementation_sha256` 随本次改动变化，池里已有节点要重新测试运行才算通过。


## 正式经验裁决（v1.6.9 卡 52b）

状态只从 `memory.reuse_revision_requested` 与 `memory.formal_*` SQLite专用事件投影，不增加表、列、索引或数据库版本。源正式经验不进入新经验初审／两轮复验。请求ID是改动事件ID；源经验ID保持稳定，版本是发布笔记的SHA-256。

宿主提交完整修订稿：在 `reuse_assessment.draft` 传 `{path, sha256}`，或使用 `memory-revision-submit --receipt FILE` 补交 `{request_id, draft:{path,sha256}}`。修订稿为绝对路径的普通UTF-8文件，最多1,000,000字节；敏感内容、非答案与新增双方括号链接拒收。没正文的请求显示“待补正文”，不派审查，可由用户关闭。改正文后必须重新审查，不能沿用旧正文的回执；最终用户操作再次复核同一正文哈希。发布只生成规范生命周期元数据，已批准正文（包括标题、空白与分隔线）不改写。

现有接入口新增 `/api/open-review/revision-body` 与 `/formal-call`；仍由本机同源／CSRF内核保护。原 `/requests`、`/dispatch` 使用改动请求ID与 `review_type=reuse_change`，证据必须包含修订稿摘要。身份卡携带完整修订稿、源ID／版本、真实任务与全部改动说明；排除源作者和本次真实任务的执行者／协作者，继续按入口程序＋模型核验独立性。现有监看进程内单独派审查线程自动准备有正文的请求，不阻塞材料投递；不另建常驻进程。缺节点／节点故障时保留待审查，不自动回退或重复执行失败节点，补选／重试沿用已有接入口。

宿主补票通过 `/api/open-review/revision-host-plan`（`request_id, plan_id`）先生成单池节点身份卡，再由 `/revision-host-receipt` 提交 `request_id, receipt`；回执绑定宿主真实任务身份、请求ID、修订稿哈希，包含 `review_type=reuse_change`、结论／正文／评分／适用条件与 `evidence_refs:[{path,sha256}]`。复用现有池选择规则：宿主没执行且不是作者时才算一票；全池不可用须用户显式选择 `user_chose_host:true`，终审材料标“无独立审查”。池回执和宿主回执均不批准经验。审查全部到齐后，包含FAIL或分歧的原始结论仍提交用户终审，不由代码假装一致通过。

用户在裁决中心操作批准／驳回。批准后新笔记成为源经验的当前发布路径，旧版本原文件移至运行目录 `memory-versions/<源ID>-<旧SHA>.md`，精确保留旧字节；索引只链接新版本。其它绑定旧版本的请求显示“版本已过期”，只能关闭或重新提交新请求，不能自动合并。宿主重新登记绑定当前源版本、同一真实任务的应用并取得该应用的用户交付后，可用 `memory-revision-resubmit --receipt FILE` 或 `/api/open-review/revision-resubmit`（`request_id, application_id, draft`）重新提交；不重复结算复用分、不沿用旧审查。驳回仅关闭本次请求。新版本路径长度不随版本数增长。新经验队列、初审和试验门禁不变。

长期未用检查选在 Worker `run_once(preflight_when_idle=False)` 的空闲分支，不调用模型。首次检查写唯一启用事件；每条经验起点取启用时间与 `published_at` 较晚者，缺发布时间取启用时间。最近调用取历史 `memory_reuse.created_at`、检索出口的专用 `memory.formal_retrieved` 事件（仅记实际返回的正式来源ID／版本及时间，不记查询正文、不加分）、交付复用结算、显式 `memory-formal-call --receipt FILE`（`source_task_id,source_sha256`）中最新者，再与起点及用户保留时间取较晚者。首次严格超过14天到期，保留后依次30／90／90天，永久分不清零。每次检查将当前新到期条目合成一个批次；已有待决批次里的条目不重复生成，用户不处理就保持待决。

裁决中心一批展示名称、最后调用时间、计时起点、当前间隔与永久分。本批“保留”对应 approve：整批记为已撤回、重新计时并升档；“删除（退役归档）”对应 reject：整批源笔记移出Vault至 `memory-retired/<源ID>-<SHA>.md`，摘链接、重建校验索引，数据库记退役，原字节可找回，不硬删除。两种操作均为用户手动决定，不由计时检查触发。

浏览器显示、审查回执版本与最终操作绑定；旧快照、正文漂移、最新回执未核验、作者／执行者身份冲突均拒绝发布。普通文件／索引异常会回滚DB与文件，失败产生的新文件移至运行目录 `_待删/` 并记说明；不生成备份。跨SQLite与文件系统没有跨进程崩溃事务：进程被强制终止时可能留下待核对文件，重试遇到冲突会停止并要求人工核对，不覆盖或删除保留版本。不把此限制称为端到端崩溃恢复通过。

## Schema 7 策略进化退役表与历史兼容边界（Wave 4 Q1 / Q2 / Q3）

- **Schema 7 六张退役表维持原状占位（W4-Q3）**：`strategies`、`strategy_audit`、`evaluations`、`evaluation_cases`、`evaluation_runs`、`promotion_gates` 六张表随 2026-10-11 策略进化退役后不再有任何业务读写，但**刻意保留建表占位、不做高风险删表迁移**，确保 Schema 7 指纹与历史库升级零风险。
- **历史只读兼容单一出口（W4-Q1）**：历史 `judge.decided`、`standby.substituted` 与历史具名审查节点（清单见 `legacy_compat.LEGACY_AGENT_NAMES`）的只读兼容入口统一收敛至 `xiaoba_agentos/legacy_compat.py`；生产 Agent 池模式（`pool`）不触发旧替补写入，同时保证线上全量历史事件链完整回放。
- **退役组件防复活（W4-Q2）**：`WorkBuddy` 内置引擎、`Headroom` 自动重启与独立 `8797` 裁决端口均已登记在 `legacy_compat.RETIRED_COMPONENTS` 并由自动化反例测试锁定拒派/停用行为。

## 评分请求恢复

材料暂不可读时，先核对原文件路径和读取权限，恢复后刷新原请求。已确认内容或初审版本变化时，只能核对历史，不能重发旧卡。历史失效事件未记录具体读盘原因，不批量撤销。列表提示数量未知时，旧行只供参考。提交后断网先核对回执，避免立即重复提交。

## 监看中心纯界面补丁（自 v1.6.42 安装后适用于后续版本）

使用固定视觉参数时，在隔离源码树编辑 `monitor/tools/visual.json`，仅使用已有字段，键按字典顺序、两空格缩进、末尾一个换行。`ink` 是浅色模式深色墨水，使用六位小写十六进制，红绿蓝上限分别为 48、64、96。`edge` 为列表内缩 6–10 像素，内层再减 12 像素。`gap` 为卡间距 4–12，`selectedBottom` 为选中卡片下留白 18–26，`logRadius` 为日志区底角 12–24，`thumbPercent` 为滚动条滑块着色比例 34–58。数值须为整数。

`icons` 可指定 agy、dsh、codex、codexDark 或 codebuddy 的静态外观。取自经用户确认的本地图标，按 64 × 64 行优先顺序、每像素四字节 RGBA 编为规范 Base64。工具自行生成 PNG。留空用内置图标。图标身份与授权需由使用者核实，像素格式检查不能判别品牌归属。

在开发树根执行 `python3.14 -B development/integrated-candidate/scripts/render_visual.py`，再用 `--check` 校验。更新受管清单时只能将各行前值衔接为上版后值，并更新该页面的后值。照常更新版本、历史与前驱声明，重建源码清单，按上版工具核验档位。回退视觉效果时将上述数据恢复为已确认值，重新走同一流程。禁止手改安装目录。

除了上述固定参数，监看中心的样式、普通标题、玻璃绘制参数、选框位置、滚动表现、拓扑几何和动效等纯呈现修改走免双审补丁。判定根据上一版分析器逐项对照实际变动。同一页面中的接口、数据处理、持久化、裁决与权限仍需独立双审。混合改动从严。无法证明只影响呈现时先分离改动验证，不能按扩展名或自行声明免审。

改动内联玻璃源后用 `node monitor/tools/inline-glass.cjs` 同步页面。安装清单的所有前值衔接上版，只更新相应受管项的后值。界面补丁要求真实源码与投影一致、重算受管清单、通过玻璃和视觉生成检查、前端测试与四套回归。导演台单页由本人终端随切换独立核验。切换仍由用户本人执行。本版修改分档程序，按前版规则独立双审。

后续版本在开发树单独跑回归时，将 `XIAOBA_TEST_PREDECESSOR` 指向已验收前驱包的 `agentos` 目录。测试先核验部署声明绑定的前版源码清单，再从该清单核验前版版本号和 20 项安装清单。补丁构包由工具自动传递该路径。v1.6.41 本身使用固定的 v1.6.40 测试数据。
