# v2.0.3 发布验收

- 审查节点来自 Agent 池，成功门槛 2。v1.6.9 起构包接受“1 份池节点结论 ＋ 1 份宿主结论”，但至少 1 份必须来自已开启且测试通过的池节点，不能两票都是宿主，宿主也不能是这次的作者或执行者；宿主票只从 `task-host-complete` 留下的结算记录取，手写的 JSON 不算。构包从验收数据库取证。“干过活的节点不能计票”只查得到任务记录里有的执行者：验收任务必须用 `--work-task` 链上来源工作任务，确实没有时用 `--no-work-task` 明确写明，两者都不写构包拒收；工作如果不是通过小八任务做的，门禁看不出来，要由发版的人选没参与过的节点。固定后台名字和备用补位组合不再验收。登录材料与节点上的模型选择不在任何自动改动范围。
- 验收需确认全回归、Skill结构验证、8技能和16知识来源哈希、源码与发布清单校验通过。
- 后续须在隔离运行环境与数据库中验收候选，发布能力关闭；真实双后台健康标记和生产审核任务须均成功，每侧输出一个独立 FINAL_ACCEPTANCE: PASS。
- 构建器从SQLite读取同源候选快照/运行/裁判/健康证据，不能用手写JSON或旧任务冒充。
- Vault只有一个活动根，无断链/环/重复父；历史系统说明和失效资产卡退出活动检索。保留业务知识，不把软件发布当经验批准。
- 活动审核候选及两阶段哈希批准记录完整保留，已发布经验才进正式经验索引；不存在候选自动批准或批量发布。
- 新skill入口真实可执行，坏配置/篡改发布fail closed。Worker启动后代码和manifest指纹一致。
- 健康是带时间的证据，不保证上游永久可用；AGY plan+sandbox不等于完整内部工具审计。
- 本节是验收门槛，不是已达成结论。v1.4.10 各门槛的实际达成情况、未执行项与证据不足项见 `docs/RELEASE_V1.4.8.md`；v1.4.3 的同类记录保留为 `docs/ACCEPTANCE_V1.4.3_EVIDENCE.md`，其证据绑定 v1.4.3 源码清单，不得继承；版本标识分层与冻结兼容名见 `docs/VERSIONING.md`。

## 经验晋升状态机（provisional → active）

- **不新增平行状态**：现有候选状态已经覆盖 provisional/active 语义。
  - provisional（未发布候选）：`pending_delivery_review`、`delivery_approved`、`revision_requested`、`delivery_rejected`、`pending_final_review`、`final_rejected`、`publication_failed`。
  - active（可被检索）：仅 `published`。`revalidation_required` 为隔离复验态，`retired` 为终态归档。
- **显式转移表**：`src/xiaoba_agentos/store.py` 的 `MEMORY_CANDIDATE_TRANSITIONS` 与 `MEMORY_REVIEW_STATUS_MAP` 是唯一权威定义，所有状态变更都经过 `validate_memory_transition()`；`retired` 为终态，任何审核都不能把已退休经验重新拉回晋升流程。
- **发布门禁**：`mark_memory_published` 只接受 `pending_final_review`/`publication_failed`，且必须存在与当前候选哈希完全一致的 final approve 记录；`memory.publish_enabled=false` 时发布在文件写入前即失败，不存在绕过人工审核的路径。批量发布 `publish()` 保持关闭。
- **检索双重门禁**：KnowLP 只负责定位；命中必须同时满足 (1) 回读 Vault 原文的 frontmatter `status: "active"`，(2) 绑定 `source_task_id` 的经验在数据库中为 `published`。数据库不可读或记录缺失时一律不放行（fail closed）。未过终审的候选不会出现在 `retrieve_hits()`/agent context 中。
- **审核回执**：`agentos memory-receipt <task_id>` 输出晋升回执（`status`/`active_retrieval`/`fully_approved`/`publish_ready`/两次批准计数/事件列表）；`agentos review` 的输出同样带 `review_id`、`previous_status`、`reviewed_status`。
- **异常路径**：审核与发布在同一事务内提交，事件写入失败则整体回滚（不留下半个状态）；发布失败写 `publication_failed` 并给出 `recovery_command`，可用 `publish-memory` 重试；文件已生效但数据库未结算时该经验会退出活动检索，等待重试结算。
- **无 schema 变更**：本次补强不新增表、列或状态，`memory_candidates` 的 CHECK 约束未改动；旧库（user_version=7）可直接初始化并通过 `schema_status()` 检查，无需迁移或回滚。

## 恢复机制验收边界

- 自动修复退役：须证明健康重探不改变任何任务的冻结状态，Worker 不再租历史修复任务、不把修复记录计为可运行；任务冻结与用户显式恢复保持可用。
- 兼容遗留数据：遗留 `resume_ready` 任务与修复记录须在模拟遗留库上验证，退役不升数据库版本、不删除历史行与审计事件。
- 恢复必须带证据：`task-resume --freeze-hash` 需完成冻结哈希、成功侧执行回执与失败侧新鲜真实健康复核；缺任一项判未通过，不能以“健康已恢复”代替，仍只补跑失败侧。
- 故障分级：单轮输出预算耗尽按任务级失败验收（不自动重发、手动恢复返回拆分提醒、不把后台标为不健康）；真实认证/网络/容量故障按后台级阻断验收。
- 不新增备份：退役与恢复路径都不得创建备份文件、备份目录或快照。
- 第二大脑固定模板：`docs/second_brain/v152_extra_nodes.json` 的两篇叶子正文须与线上原文逐字节一致，第三项只改 `10_治理与裁决/故障自愈与任务恢复.md` 的 body；生成树门槛（唯一父链接、无断链/环）不等于用户批准经验。
- 本节是验收门槛，不是已达成结论；正式独立审核仍由 Agent 池里合格的审查节点执行，辅助模型的报告与预审不替代它。


v1.6.15 的经验分类与受控验证契约见 docs/EXPERIENCE_TRIALS.md；该版 method 仍需真实新执行与独立双审后再由用户终审。历史候选不批量迁移。

J11b 将该方法门禁更新排在 v1.6.16；v1.6.15 的历史验收文本不因此追改。v1.6.16 的候选验收要求、阻断反例和实测状态见 [ACCEPTANCE_V1.6.16.md](ACCEPTANCE_V1.6.16.md)。

## 发布验收的轮次与独立选席

首轮填写 `--preflight-round 1` 和 `--preflight-deferred-ledger LEDGER`，并绑定当前稿件的隔离环境。必须提供来源工作任务，确无来源时使用 `--no-work-task`。优先指定两名实测就绪、相互独立且未参与本轮工作的池审查员。只有一名合格池审查员时，仍需第二席独立宿主及其完整身份。未启用或仅协作的参与记录也用于同源回避。直接调用普通提交命令不能代替预检。有轮次的只读预检核对审查计划，无轮次仅做静态检查。

第二轮起指定连续轮次，补充 `--preflight-previous-db DB --preflight-previous-task TASK --preflight-previous-root AGENTOS`，按顺序提交 `--material DIFF --material CHECKLIST`。差异逐字节核对，含源码清单本身。问题复核表由审查员逐条核实。每轮同稿双审，旧票不能替代新票。

三轮未收敛时停止。第四轮只允许本人在交互终端通过 `--preflight-confirm-continuation` 核对并明确确认同版同范围续审。只给参数无效。之后逐轮核对前驱、首稿范围、第三轮任务、上轮任务和本轮变更，范围外重新裁决。续审确认不授权发布。

### 显式发布验收声明

发版工具用 `scripts/submit_release_acceptance.py` 提交，且派审前必须完整声明预检上下文；缺目标版本、活动前驱清单哈希、项目/助理安装根、实际审查员或作者/执行者身份（或明确无人）时 fail-closed，不派审。示例：`scripts/submit_release_acceptance.py --config CONFIG PROMPT --memory-kind audit --work-task TASK_ID --preflight-round 1 --preflight-deferred-ledger LEDGER --preflight-expected-version VERSION --preflight-predecessor-sha256 LIVE_SOURCE_MANIFEST_SHA --preflight-project-root PROJECT_ROOT --preflight-assistant-root ASSISTANT_ROOT --preflight-reviewer REVIEWER_ID --preflight-reviewer SECOND_REVIEWER_ID --preflight-author AUTHOR_ID --preflight-executor EXECUTOR_ID`；多个身份可重复对应参数，无作者/执行者时分别使用 `--preflight-no-author` / `--preflight-no-executor`。前驱哈希应取活动发布的 `agentos_source_manifest_sha256`，不能用候选树自身清单哈希替代。`--preflight-only` 只报告，不派审。工具强制传入 `submit --release-acceptance`，快照冻结 `review_context.release_acceptance: true`。普通 submit 冻结 false，不会因为题面引用两个验收结论标记而被识别成发布验收。宿主审查、宿主补票仍按自己的身份与上下文要求结论。

兼容口径：仅缺少该字段的历史快照保留原题面双标记判据；显式 false 不回退，显式 true 不要求题面标记。历史快照及哈希不重写。

未评分事件的 reason 使用 `no_scoring_source`（无评分来源）、`kind_not_method_rule`（分类不适用）、`mock_or_non_pool`（mock 或旧非池协议）、`host_draft`（宿主草稿）、`no_review_receipts`（尚无审查回执）。原因由价值评分函数同次求值返回，候选插入不重复判断 requires_review_vote。

页面安装清单的 before 基准为上一已发布 v1.6.10 的 after。测试夹具 `tests/fixtures/review-ui-v1.6.10.json` 来自已上线不可变包 `工作区/小八AgentOS-v1.6.10-热修/releases/v1610-r3/v1.6.10/agentos/src/xiaoba_agentos/review_ui_assets/manifest.json`；该版页面与 v1.6.9 相同。它是发布契约的固定测试输入，不从当前开发清单推导。

干活分更正接口接受 `outcome: "void"`、非空 `void_reason` 和 `evidence_refs`，仅作废已结算自动样本。保留冻结身份与回执哈希，points/tasks/success_rate 归零；事件 delta 为原分数取负，void 为 true。相同评价ID、相同内容可幂等重读，不能恢复计分或再次更正作废行。统计与近四周择优样本均排除 void。

已完成但缺候选的修复在价值分丢弃时不插候选、不发 candidate_staged；保留原已完成 result/provenance 与 task.completed 哈希，另记价值评分决策。放弃或取消后的恢复通知采用读取过滤：保留通知及原事件，不自动伪造用户确认；doctor 和待处理计数使用相同过滤。

复用改动派审按原请求版本、原指派记录尝试；仅未出合格且已确认来源的回执算软失败。下个空闲周期每张未合格卡最多再派一次，合格卡不重跑；仍失败显示“待人工补派”。硬异常、在途或中断的不确定尝试停止自动补派，不自动换节点。尝试及可见状态写入既有事件链，不新增数据库表、列或索引。

仓库级 Python 测试入口顺序检查覆盖所有 test*.py / *_test.py，没有排除目录（卡 60 已改正监看中心仓库副本的 12 处）。已有测试只把主入口移到文件末尾，避免直接运行时漏收后面的定义。

构包要求验收任务快照里 `review_context.release_acceptance` 为 true；题面里的结论标记不能代替这项声明。

## 本版专项回归

用隔离材料依次覆盖临时读盘失败、恢复后复用原请求、确认正文变化再恢复、过期按钮、双击与轮询交错。核对普通任务交付、已有有效回执只补缺席、历史确认不重复、未授权审批为零。对照前驱清单逐项核验 20 个界面目标。真实派工、整版回退和发布结论另需相应证据。
