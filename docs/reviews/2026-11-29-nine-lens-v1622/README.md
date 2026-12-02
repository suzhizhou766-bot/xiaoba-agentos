# 2026-11-29 九项复盘（v1.6.22）

权威防复发条文已写入第二大脑 `40_工作流/AgentOS发版流程.md` 的「九项复盘补遗（2026-11-29）」第 11–13 条；**不改写** 2026-11-22 唯一十条。

## 一句话结论

最本质问题不是缺功能，而是生产者-消费者契约未机械化，叠加验收轮次充当 CI。v1.6.20–22 热修链是症状。

## 本回合代码修复（权威树未提交）

路径：`xiaoba-agentos` 工作区（非外层 `Documents/小八AgentOS/src` 投影）

- `value_queue._default_value_review_runner`：`BackendRunner` → `BackendRegistry` + 真实 `ReviewStore`/`AgentPool` 构造
- `needs_info`：双评分回执齐但仍要求补材料时停止重复派工；监看展示「待补材料」
- 回归：`test_default_dispatch_and_current_needs_info`（已本地通过）

纳入下一版时按第十条写清「新增回归测试 ← 踩坑日期」。

## 可视化

会话 Canvas：`xiaoba-v1622-nine-lens.canvas.tsx`（可在 Cursor 中打开旁路查看）。
