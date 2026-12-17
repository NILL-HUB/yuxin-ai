# TurnContext 跨模块统一评估（2026-12-18）

> 调研/评估快照（非权威）。评估对象：把「人格 + 记忆 + 用户目标 + 会话历史/摘要 + 待办与
> 未完成事项 + 主动式事件 + 定时/后台任务 + 时间/执行位置」收敛成每轮唯一的 `TurnContext` 装配。
> 本文只给收益/代价与分阶段建议。**实施状态（2026-12-18）：方案 A 已落地主体，方案 B 未实施**（见第 7 节）。

## 1. 现状核实（代码级）

| 上下文来源 | 当前装配位置 | 问题 |
|---|---|---|
| 会话历史 + 摘要 + token 预算 | `internal/core/context/orchestrator.py::ContextOrchestrator.build_turn`（assistant/debug/app/openapi/wechat 共用） | 只管历史/摘要/预算，不含记忆/目标/时间/主动事项 |
| 长期记忆 + 用户记忆 + 当前时间 | `internal/core/agent/turn_context.py::build_turn_context` | 被 `FunctionCallAgent._llm_node` 与 `DirectAnswerExecutor` 拼到当前用户消息；`ReACTAgent` / `DeepThinkingAgent` 曾把长记忆/用户记忆/时间拼进 **system prompt**（路径不一致，同时破坏 provider 前缀缓存）；**方案 A 已统一修复（见第 7 节）** |
| 活跃用户目标 | `assistant_agent_service._chat_impl` 里在记忆召回后调用 `UserGoalService.build_context(account.id)` 手工拼进 `user_memory_text` | 仅首页助手链路；应用运行时/`AppRuntimeService` 只传 `long_term_memory/user_memory`，没有目标上下文；**方案 A 已拆为独立 TurnContext section 并全链透传，应用入口仍默认空（见第 7 节）** |
| 定时任务 / 主动式事件 / 未完成工作项 / 后台任务 / 工作台产物 | `schedule_execution_service` 拼时间和计划 prompt；`proactive_event_service` 独立研判；`work_item_service` 通过 run/入口触发；后台任务走 watcher 与进度事件 | 没有统一的「本轮相关事项」上下文；主要靠各入口自己的 prompt，用户常感到“偶尔记得/偶尔失忆” |
| 执行位置 / 附件 / 子代理 / 业务时区 | `execution_target_context.py`、`attachment_context.py`、`subagent_context.py`、`business_time.py`、`conductor_service._build_user_context_section` | 分别装配，`context_orchestrator` 不感知 |

其他事实：
- `ConversationProfile.memory_scope / surface / allows_user_persona` 已能表达入口差异，但现有各上下文拼装点并未全部按 profile 过滤（例如 `AppRuntimeService` 与 `assistant_agent_service` 的注入内容不同）；
- `ContextOrchestrator` 已统一历史/摘要/预算（含 `ContextBudget`、ContextLedger 日志），是后续统一最容易复用的地基；
- 现有 21 处 `build_context` / `build_turn_context` / `prepend_turn_context` 调用（非测试）分散在 agent/executor/service 多层；`strip_turn_context` 还被审批/失败重试用来还原用户原始诉求（改上下文块格式必须同步改它）。

## 2. 收益（Pros）

1. **行为一致性**：主对话、直答、多 Agent、ReAct、DeepThinking、定时任务、应用运行时看到同一套「当前用户/当前事项/当前目标」事实；修复现有 ReAct/Deep 把动态记忆写进 system 从而破坏缓存/与 FunctionCallAgent 不一致的问题。
2. **新增来源只改一处**：后续接「未完成工作项 / 主动式动态 / 日程 / 后台任务 / 工作台产物 / 最近事实账本」时只写 section provider 与预算规则，不用在 6 个入口各拼一遍。
3. **隐私与可见性可审计**：统一按 `ConversationProfile.surface / memory_scope` 过滤 section（用户端/应用/调试/管理端），机密记忆确认与 PII 规则集中处理，避免某入口漏过滤。
4. **前缀缓存与成本更可控**：统一把动态内容放用户消息、静态内容留 system，集中管理 token 预算与裁剪优先级，避免重复注入/遗漏。
5. **可观测与可测试**：`ContextLedger` 可记录本轮注入的 section、来源、字符/token 数、相关度与丢弃原因，便于排障、回归测试与 AB 评估。

## 3. 代价与风险（Cons）

1. **Token 膨胀与延迟**：目标/主动事件/工作项/后台任务全部注入会显著增加 prompt 体积与模型延迟，甚至稀释任务指令、降低准确率；必须做相关性排序、时间/距离衰减、预算配额与按需触发，不能“全量塞”。
2. **跨模块改造面大**：涉及 6+ 个服务/执行器、`turn_context`、`ContextOrchestrator`、`UserGoalService`、`MemoryRecallPolicy`、`ConversationProfile`、审批续跑解析；同步外部调用多（DB/Redis/召回可能慢），必须 fail-open、异步预算、避免把原 2.5–10s 记忆预算叠加到每个来源。
3. **前缀缓存回归风险**：当前刻意把动态上下文放用户消息；统一时若误把某类动态字段移入 system prompt，会让历史前缀逐轮变化、缓存命中率下降、成本上升（ReAct/Deep 已是反例）。
4. **隐私/权限泄漏**：主动式事件、工作项、日程、跨会话摘要、机密记忆分属不同归属和权限域；统一聚合前若没有 profile/owner 过滤与输出脱敏，可能把 A 会话/管理员/他人的内容带进当前轮。
5. **噪声与主题漂移**：未完成事项/主动动态/长期目标往往与当前问题弱相关；盲目注入会让模型“答非所问/老提旧事”，需要“相关性闸门 + 用户可关闭 + 可观测”，这本身依赖评测（见下）。
6. **测试与回归成本**：现有大量单测直接断言 `build_turn_context` 输出标签/字符串与 `strip_turn_context` 行为；审批复活、失败重试、历史回放、`task_query_display` 等均依赖这些块，替换契约必须一轮全量回归 + 真实多轮 E2E，不能只跑单测。

## 4. 方案分级与建议（先评估后实施）

### 方案 A（2026-12-18 已落地主体）：统一现有动态上下文契约

- 已把 `turn_context.py` 升级为 `TurnContext` 模型/构建器：统一纳入 `long_term_memory / user_memory / user_goals / current_time`，section 以 `(kind, tag, text, source)` 表示；按 `ConversationProfile.memory_scope` 过滤并保留 `<用户长期记忆>`/`<长期记忆>`/`<用户长期目标>` 标签（同步更新 `strip_turn_context` / `strip_empty_memory_blocks`）；
- 已把 ReAct/DeepThinking 的动态记忆/时间迁到用户消息（保持前缀缓存）；`ContextOrchestrator` 继续负责历史/摘要/预算，两者边界清晰；
- **未落地**：`context_ledger` 持久化 section 明细与丢弃原因（当前只有 `TurnContext.trace()` debug 日志）
- 收益：立刻消除路径不一致、把目标从记忆文本拆成独立 section、为后续来源扩展提供骨架；风险主要在回归测试与缓存，范围可控。

### 方案 B（中高风险，分阶段）：扩展新来源

- 在方案 A 的 section 契约上逐个接入：
  1. 活跃用户目标（assistant + 应用 owner 适用场景）；
  2. 未完成工作项 / 待办 / 临近日程（相关性 + 时间窗 + 配额）；
  3. 后台任务 / 定时任务最近结果（只在存在运行中/最近失败时注入摘要）；
  4. 主动式动态（仅在用户主动打开/档位允许且与当前主题相关时注入摘要，不注原文）；
- 每个来源独立开关、独立 token 上限、失败静默；各入口可见性由 `ConversationProfile` 统一决定；
- 必须与第 4 项（AB 评测矩阵）一起跑：基线对比 token/延迟/缓存命中/任务正确率/隐私不泄漏，不能只凭体感开启。

## 5. 结论

- **收益**：对“私人助理连贯性”（跨轮记得目标、待办、主动事件）与架构一致性有明显价值，且能修掉现有 ReAct/Deep 的动态上下文写 system 的缓存问题；**但它是跨模块中大型重构，不是 prompt 层小修**。
- **成本/风险**：token/延迟与缓存回归、跨模块测试面、隐私隔离是主要风险；必须分阶段、按 profile 过滤、带 context ledger 与评测基线推进。
- **建议**：方案 A 已于 2026-12-18 落地主体（范围与未落地边界见第 7 节）；方案 B 的每类来源单独立项，先补第 6 节基线评测、再全量接入。不要在未测前一次性“全塞进每轮上下文”。

## 6. 待补基线（启动前必须测）

- 各入口当前上下文 token/字符分布、前缀缓存命中率、首 token/整轮延迟；
- 当前跨轮“目标/待办/主动事件”使用失败案例样本（用户说“我上次说的…”时实际召回情况）；
- 与方案 A/B 对照的评测矩阵：记忆引用准确率、任务正确率、无关历史污染率、隐私/机密越权为 0。

## 7. 方案 A 落地状态（2026-12-18）

已落地（`turn_context` 单一权威 + 入口 profile 过滤）：

- `turn_context.py` 升级为 `TurnContext` / `TurnContextSection`（kind / tag / text / source），`TurnContext.build()` 按 `ConversationProfile.memory_scope` 过滤 section：记忆允许 `USER_ACCOUNT / APP_OWNER_OR_CALLER / DEBUG_RECALL`，用户长期目标仅 `USER_ACCOUNT`，当前时间始终保留；section 顺序固定为长期记忆 → 用户长期记忆 → 用户长期目标 → 当前时间。`render()` 是唯一渲染口径；`trace()` 返回不含正文的 kind/tag/source/chars 元数据并写 debug 日志。
- `strip_turn_context` / `strip_empty_memory_blocks` 同步识别 `<用户长期目标>`。
- `FunctionCallAgent`、`ReACTAgent`、`DeepThinkingAgent`、`DirectAnswerExecutor` 统一经 TurnContext 把动态内容写到**当前用户消息**；ReAct/Deep 不再把记忆/时间拼进 system（`deep_thinking_system_prompt` 保留占位符供格式校验，运行时以空占位格式化后 `strip_empty_memory_blocks`；`DeepThinkingAgent._build_deep_system_prompt` 独立可测）。
- 用户目标从 `user_memory_text` 拆出：`assistant_agent_service` 产出独立 `user_goals_text`，经直答/单 Agent/多 Agent 执行器、`SubagentHostContext` 与 `AgentTaskExecutor` 的 `AgentState.user_goals` 全链透传；`DirectAnswerExecutor._memory_progress_sse` 不再混入目标。`AppRuntimeService.build_agent_state` 支持可选 `user_goals`（默认空，暂无应用目标来源）。
- 测试覆盖：TurnContext 模型/顺序/过滤/trace/strip、FunctionCall 与 ReAct 的 system 不含动态内容 + user message 注入、profile 过滤（`web_app` 不注入目标）、DirectAnswer 目标独立与进度载荷隔离、Deep system 稳定性、assistant service 目标拆分与直答转发；本轮相关定向回归 306 passed。

未落地 / 保留边界：

- `ContextOrchestrator` 仍只负责历史/摘要/token 预算与自身 ledger；TurnContext **未**并入持久化 `ContextLedger`，当前仅 debug 日志 trace，没有持久化 section 明细/丢弃原因。
- 方案 B 新来源（未完成工作项/待办/日程、后台任务最近结果、主动式动态、工作台产物等）**未接入**；`AppRuntimeService` 仍没有目标来源（默认空）。
- `build_subagent_resume_host` 的审批复活子代理仍不继承主对话记忆/目标（沿用「子代理 prompt 自包含」既有约定，见方法 docstring）；主链路派发的子代理已继承 `long_term_memory/user_memory/user_goals`。
- 尚未跑方案 A/B 的 AB 基线评测（token/延迟/缓存命中/任务正确率/隐私不泄漏）。
