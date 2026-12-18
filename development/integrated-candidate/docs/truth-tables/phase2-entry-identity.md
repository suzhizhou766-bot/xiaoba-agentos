# 2C 审查入口身份（补充表，不替换池审查原表）

本表只覆盖审查入口身份的计算。原表 `docs/truth-tables/pool-review.md` 仍是池审查与冷却判定依据，两表分开报告、分别销项；扩展用例与原表存在重叠，**不能相加计数**。本候选未上线、不提供真实授权功能；本次候选需要双审（至少两席独立审查），模拟中的任何一席都不构成发布许可。

| 当前状态 | 操作 | 预期结果 | 可执行测试（test_phase2_identity.ReviewIdentity） |
|---|---|---|---|
| 同一程序软链和真实路径、模型相同 | 池与宿主补票或两席池节点投票 | 拒绝；已参与者的同源别名同样排除，不改原入口配置 | test_same_source_denied |
| 同一普通入口、不同模型 | 计算来源键 | 按已有规则产生两个键，仍需分别就绪 | test_different_model |
| 已归类的 CLI | 计算来源键 | WorkBuddy/CodeBuddy 同族；DSH 忽略模型 | test_family_tokens_preserved |
| 入口为循环软链 | 计算来源键 | 身份不可验证，拒绝计算独立席位 | test_loop_not_independent |

## 新增负例（同一身份比较，单独计行）

| 当前状态 | 操作 | 预期结果 | 可执行测试（test_phase2_identity.IdentityNegatives） |
|---|---|---|---|
| 池行缓存绝对入口，宿主只填真实路径 | 计算并比较来源键 | 同一程序只有一个键；另一条软链别名同样合并 | test_cached_absolute_row_matches_bare_host_entry |
| 已登记的家族键或测试夹具相对入口 | 计算来源键 | 原样返回，不被当成文件别名 | test_relative_family_tokens_are_returned_verbatim |
| 绝对入口在虚拟路径上尚不存在 | 计算来源键 | 保留原有词法路径与虚拟路径语义，不因缺失改写身份；就绪另判 | test_absent_absolute_entry_keeps_virtual_path_semantics |
| 入口是悬空软链 | 计算来源键 | 不吞并目标身份，不冒充真实文件；`_entry_present` 为假 | test_dangling_alias_does_not_adopt_target_identity |
| 池节点或宿主身份为循环软链 | 计算来源键 | 两种角色都拒绝计算，抛 `ValueError`，不产生席位 | test_unverifiable_link_refused_for_both_roles |
| 同源不同模型 | 计算并比较来源键 | 仍算两个键；一席池节点加独立宿主可成对，未被过度拒绝 | test_independent_models_are_not_over_rejected |

## 家族别名合并（同一身份比较，单独计行）

以下行只核对“缓存绝对入口先核实真实文件、再判定家族”这一层；不涉及启动、模型、就绪或验票门槛。

| 当前状态 | 操作 | 预期结果 | 可执行测试（test_phase2_identity.FamilyAliasIdentity） |
|---|---|---|---|
| 池行缓存的普通别名指向 codex/dsh/workbuddy/codebuddy 真实文件（别名任意、`agent_type` 空或 other） | 计算并比较来源键 | 别名与真实文件同源同模型；WorkBuddy 与 CodeBuddy 仍同族 | test_alias_collapses_on_known_family |
| 同上一行，与已登记的显式家族节点（`cli:<family>` 或 `agent_type` 已填）比较 | 计算并比较来源键 | 同一个键；不因入口是缓存绝对路径而分裂成两席 | test_alias_matches_explicit_family_token |
| DSH 别名与真实 dsh 文件、模型不同 | 计算并比较来源键 | 仍同源（DSH 忽略模型），不因模型不同产生第二席 | test_dsh_alias_ignores_model |
| 链接自身文件名为 dsh/codex/workbuddy/codebuddy 的循环软链（含两链互指） | 计算来源键 | 拒绝计算，抛 `ValueError`；文件名像家族名也不提前返回家族键 | test_family_named_loop_is_refused |
| 文件名为 codex 的悬空软链 | 计算来源键 | 保留链接自身配置路径，不冒充 `cli:codex`、不吞并读不到的缺失目标；`_entry_present` 为假 | test_family_named_dangling_link_keeps_its_own_path |
| 虚拟或离线绝对入口，文件名是家族名（dsh） | 计算来源键 | 保留原有家族键语义（`cli:dsh`）；不因缺失改为就绪 | test_virtual_family_path_keeps_family_token |

## 程序级重复身份复核（同一身份比较，单独计行）

单行身份表达不了“家族键”和“裸文件键”指向同一个可执行程序：软链 `dsh -> dsh-real` 报 `cli:dsh`，实体报裸路径 `…/dsh-real`。以下行只核对“同一个已核实的 CLI 程序且同模型（任一方为 DSH 时忽略模型）不能占两席”这一层，复用 `review_binding` 的排除/重复身份复核；不读取程序内容，不改历史票键、阈值、真实就绪或配置，虚拟夹具与悬空入口一律不参与该判定。

| 当前状态 | 操作 | 预期结果 | 可执行测试（test_phase2_identity.ProgramDuplicateIdentity） |
|---|---|---|---|
| 池/池：`dsh` 软链→`dsh-real`，实体 `agent_type=other`，同模型；入口缓存/不缓存两种 | 计算并比较来源键后复核程序 | 两个来源键不同但程序相同，`check_pair` 拒绝；不改已算出的键 | test_pool_pair_same_program_refused |
| 软链文件名为 codex/workbuddy 且指向另一处的真实文件 | 同上 | 家族键与裸文件键不同仍判同程序，拒绝 | test_family_named_alias_refused |
| DSH 软链与实体、模型不同 | 同上 | DSH 忽略模型，仍拒绝，不因模型不同产生第二席 | test_dsh_alias_different_model_refused |
| 池节点 + 带 entry/model 的宿主，指向同一程序且同模型 | 复核池/宿主 | 拒绝，宿主不能算第二席 | test_pool_seat_and_same_program_host_refused |
| 同一非 DSH 程序、两个不同模型 | 复核池/池 | 按原规则仍是两席，`check_pair` 通过，未过度拒绝 | test_same_program_different_model_allowed |
| 池内有第三个独立程序 | 选席 | 仍选出两席（A+第三个），不因重复行阻断 | test_third_independent_node_still_selected |
| 池内只有同一程序的两种写法 | 选席 | 报「同一入口程序…」阻断并只留一席，不硬凑两席 | test_duplicate_only_pool_reports_same_entry |
| 作者/执行者用其中一种写法，另一种写法仍在池里 | 排除复核 | 另一种写法一并排除；宿主与作者同程序时抛错；无关节点不受影响 | test_author_alias_excluded |
| 两池 `release_acceptance`，两份结论来自同一程序两种写法 | 验收复核 | 返回「结论的入口程序和模型不是彼此独立」 | test_two_pool_release_acceptance_refused |
| 两池 `release_acceptance`，第二份结论来自独立程序 | 验收复核 | 通过；换成同程序写法则拒绝 | test_release_acceptance_keeps_independent_pair |
| 虚拟/离线入口与悬空软链 | 计算程序身份 | 无可核实程序，不参与程序复核；`_entry_present` 仍为假 | test_unverifiable_entries_have_no_program_identity |
| 五节点同模型（A=codex 软链→B、B 为裸实体、C 另一处 codex、D/E 独立；周分 9/8/7/6/1，样本 4/0/5/5/0，上次派活 1/1/1/10/8），池取 A/B/C | 第二席重选 | 不跑 A+B（同程序）也不跑 A+C（同键），只剩一席即阻断，不硬凑 | test_three_node_pool_blocks_without_duplicate_pair |
| 同上，池取 A/B/C/D | 第二席重选 | 保留 A 为首席；第二席跳过 B（同程序）与 C（同键），按原规则选出 D | test_four_node_pool_second_seat_skips_alias |
| 同上，池取 A/B/D/E | 第二席重选 | B 虽上次派活更早但属同一程序，改按低样本选出 E，不退回高样本 | test_four_node_pool_second_seat_prefers_low_sample |
| 同上，池取 A/B/C/D/E | 第二席重选 | 仍为 A+E；未另造排序、未扩阈值，同键排斥与低样本优先都由原 `choose_pair` 决定 | test_five_node_pool_skips_alias_and_family |

## 宿主票入口身份（同一身份比较，单独计行）

宿主补的那一票在结论里只有 `host_id` 和模型：入口路径留在 `build_release.host_vote_conclusion` 校验过的冻结快照里，`gate_node` 又把池行的入口丢了，所以上一段的程序复核在末端只能比池对池。以下行只核对“宿主身份从同一份冻结记录取回、先自证完整再与票对齐、最后走原 `program_conflict` 与已登记来源键比一次”这一层：不改结论结构、不新增证据字段、不另开校验路径，也不改宿主票数量、阈值和就绪判定；宿主入口按 CLI 路线读（`review_binding` 冻结的正是 `{id, entry, model}` 三键）。**记录一旦声称了宿主，三项必须都非空且与票一致**，否则拒这一票、绝不退回 `host:<id>` 当独立席；没有宿主块（无 `task`、快照解不出、`host` 缺失或为 null）仍按旧行为。悬空或缺失的入口仍按上段原语义处理（保留链接自身路径、就绪另判），只有完全无法核实的链接才拒这一票。

| 当前状态 | 操作 | 预期结果 | 可执行测试（test_phase2_identity.HostVoteEntryIdentity） |
|---|---|---|---|
| 池节点入口是 `codex` 软链、家族 token 写法或实体写法，宿主冻结记录指向同一真实文件、同模型 | 池经 `gate_node` 后与宿主复核程序 | 拒绝，返回「结论的入口程序和模型不是彼此独立」；家族 token 与真实路径同样合并 | test_pool_alias_and_real_path_host_refused |
| 池行过 `gate_node`（构包里会再过一次） | 读池行 | 原四键取值与语义不变，另保留 `entry`/`entry_program`/`model`/`agent_type`/`interface`；旧的只有四键的行仍可用，宿主冲突不再因缺字段而看不见 | test_gate_node_keeps_the_entry_the_gate_needs |
| 宿主票只带 `host_id`/模型，结论或证据上另写了入口字段 | 取宿主身份复核 | 只用 `task.execution_snapshot_json` → `review_context.host` 的 id/entry/model；结论上手写的 `entry`、`entry_program` 与顶层 `snapshot`/`host_entry` 一律不参与判定 | test_frozen_snapshot_not_the_conclusion_supplies_the_host_entry |
| 冻结记录只有 `id`+`model`（构包实际形状，缺 entry），或缺 id、缺 model | 验收复核 | 拒绝，返回「冻结记录里的宿主身份不完整（缺 …），不能算独立一票」；补全 id/entry/model 后照常判（含多带键） | test_frozen_host_without_entry_is_refused |
| 冻结记录的 entry 是空串或纯空白 | 验收复核 | 同上，按“不完整”拒绝，空白不算填了入口 | test_blank_frozen_host_entry_is_refused |
| 冻结记录的 model 与结论 model 不一致（或结论 model 为空/纯空白）；仅首尾空白差异不算不同 | 验收复核 | 拒绝，返回「宿主的模型和冻结记录不一致，不能算独立一票」；同一模型只差首尾空白仍通过 | test_frozen_host_model_must_match_the_vote |
| 池与宿主是两个不同真实程序，或同程序不同模型（非 DSH），或宿主入口是家族 token 的既有夹具形状 | 验收复核 | 通过；正常“一席池 + 一席宿主”的任务不被误杀 | test_independent_pool_and_host_program_allowed |
| 票上的 `host_id` 与冻结记录里的宿主 id 不是同一个 | 验收复核 | 拒绝，返回「宿主票的宿主身份和冻结记录不一致」；一致时同一条记录照常计票 | test_host_id_must_match_the_frozen_record |
| 池节点是 `dsh` 软链、宿主记录是 `dsh` 实体文件、两边模型不同 | 验收复核 | DSH 同源忽略模型，仍拒绝，不因模型不同多出第二席 | test_dsh_host_and_pool_alias_conflict_ignoring_model |
| 宿主记录里的入口是循环软链（身份无法核实） | 验收复核 | 拒绝并返回「宿主入口身份无法核实，不能算独立一票」，不按“独立”放行 | test_unverifiable_host_entry_is_not_a_second_seat |
| 旧证据没有可用宿主块（无 `task`、快照解不出、`host` 缺失或为 null、host 不是对象），或证据上带额外字段 | 验收复核 | 旧回执仍按 `host:<id>`+模型走，既不误杀也不新放行；一旦记录确实声称了宿主身份，额外字段不能把已可见的冲突放过去 | test_legacy_evidence_and_extra_fields_stay_compatible |
| 仓库既有断言的那份证据（宿主结论 `model=grok`、无 `task`、池行 `independence` 为元组） | 验收复核 | 仍通过；换成两票宿主或宿主是作者则拒绝，未被新检查误杀 | test_repository_pool_dispatch_host_evidence_shape_still_accepted |

## 绑定与边界

- 行到方法：上表五段共 43 行，分别绑定 4 条冻结断言、6 条新增负例、6 条家族别名用例、15 条程序级复核用例与 12 条宿主票入口身份用例；方法名与 `tests/test_phase2_identity.py` 一一点名，联测时逐条检查实际加载且成功，跳过、预期失败、换绑、漏行、表或测试文件摘要漂移都不算通过。
- 修复范围：`src/xiaoba_agentos/pool_dispatch.py::entry_program`（CLI 绝对入口先核实真实路径，再判定家族；显式家族键与虚拟路径语义不变）＋新增的 `program_identity`/`program_conflict`、`select_reviewers` 第二席重选与 `_distinct` 程序复核、`release_acceptance` 两池复核；`src/xiaoba_agentos/review_binding.py::check_pair`/`expand_exclusions` 只加程序级复核。本轮再补宿主票：`gate_node` 带上程序复核必需的入口字段（不改原四键），`release_acceptance` 经 `frozen_host_identity`/`host_vote_program_node` 从冻结记录取宿主 id/entry/model，**存在冻结宿主记录时要求三项非空且与票（host_id、model）一致**，再用原 `program_conflict` 和已登记来源键复核池/宿主；没有可用宿主块时退回旧 `host:<id>`+模型语义。`review_binding.py` 本轮未改。不改启动位置/启动参数、节点配置、模型、真实就绪判定（`node_readiness`/`_entry_present`/`require_entry`）、投票数量与验票门槛；旧票已冻结的来源键不手改、不回写，身份不一致时重新取证和选席。
- 重选规则：冲突时保留已选第一席，只把与它同一实际程序的其它行移出候选，再把含第一席的整个候选列表交给原 `choose_pair` 一次取整对；同键排斥、低样本优先、上次派活排序全部沿用原实现，不另造顺序、不扩阈值。
- 软链安全语义：核实成功才归一或映射家族（别名→`codex`/`dsh` 家族键）；悬空软链保留链接自身路径，既不吞并目标身份也不冒充真实文件，真实就绪仍由 `_entry_present`/`require_entry` 拒绝；循环软链与不可核实的链接一律抛 `ValueError` 拒绝计算，调用方按“无席位”处理，绝不按“独立”处理。
- 保守规则：失效、循环、未知身份拒绝计算身份；混合代码/版本文件/改布局/候选自授/证据漂移一律按原分档规则处理，不降低 migration，不开单审。只允许在已授权前驱下做窄 CSS 色值模拟，且仍走双审。
- 结果复算：真值表与离线分档模拟由父会话另行核对，脚本一律在 cwd 内临时 HOME/TMPDIR 下离线执行并输出 SHA256；模拟器不进入发版包，也不是四个真实入口均已改造的证明。
