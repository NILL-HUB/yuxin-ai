# TurnContext 跨模块统一评估（2026-12-18）

> 调研/评估快照（非权威）。评估对象：把「人格 + 记忆 + 用户目标 + 会话历史/摘要 + 待办与
> 未完成事项 + 主动式事件 + 定时/后台任务 + 时间/执行位置」收敛成每轮唯一的 `TurnContext` 装配。
> 本文只给收益/代价与分阶段建议。**实施状态（2026-12-18）：方案 A 与方案 B（用户账户入口五类新来源）已落地并完成定向测试与隔离账号真实模型 A/B 冒烟；正式统计评测基线仍未做**（见第 7、8 节）。

## 1. 现状核实（代码级）

| 上下文来源 | 当前装配位置 | 问题 |
|---|---|---|
| 会话历史 + 摘要 + token 预算 | `internal/core/context/orchestrator.py::ContextOrchestrator.build_turn`（assistant/debug/app/openapi/wechat 共用） | 只管历史/摘要/预算，不含记忆/目标/时间/主动事项 |
| 长期记忆 + 用户记忆 + 当前时间 | `internal/core/agent/turn_context.py::build_turn_context` | 被 `FunctionCallAgent._llm_node` 与 `DirectAnswerExecutor` 拼到当前用户消息；`ReACTAgent` / `DeepThinkingAgent` 曾把长记忆/用户记忆/时间拼进 **system prompt**（路径不一致，同时破坏 provider 前缀缓存）；**方案 A 已统一修复（见第 7 节）** |
| 活跃用户目标 | `assistant_agent_service._chat_impl` 里在记忆召回后调用 `UserGoalService.build_context(account.id)` 手工拼进 `user_memory_text` | 仅首页助手链路；应用运行时/`AppRuntimeService` 只传 `long_term_memory/user_memory`，没有目标上下文；**方案 A 已拆为独立 TurnContext section 并全链透传，应用入口仍默认空（见第 7 节）** |
| 定时任务 / 主动式事件 / 未完成工作项 / 后台任务 / 工作台产物 | `schedule_execution_service` 拼时间和计划 prompt；`proactive_event_service` 独立研判；`work_item_service` 通过 run/入口触发；后台任务走 watcher 与进度事件 | 评估时没有统一的「本轮相关事项」上下文；**方案 B 已通过 `TurnContextSourceService` 统一接入（仅 `USER_ACCOUNT` 入口，见第 8 节）** |
| 执行位置 / 附件 / 子代理 / 业务时区 | `execution_target_context.py`、`attachment_context.py`、`subagent_context.py`、`business_time.py`、`conductor_service._build_user_context_section` | 分别装配，`context_orchestrator` 不感知；本轮未改变这些独立上下文 |

其他事实（2026-12-18 方案 A+B 落地后）：
- `ConversationProfile.memory_scope / surface / allows_user_persona` 是动态 section 可见性的唯一权威（`TurnContext.build()` 与来源服务双重过滤）；用户账户（`assistant_agent`）可读私有来源，应用运行时/调试/管理端不读取；
- `ContextOrchestrator` 统一历史/摘要/预算，并新增 `merge_message_ledger_section()` 供 TurnContext 账本合并写入 `Message.context_ledger["turn_context"]`（保留原有 recent/summary 等分区）；
- 动态上下文统一入口已收敛到 `turn_context.py`（内置 section + 外部来源 payload），`FunctionCallAgent` / `ReACTAgent` / `DeepThinkingAgent` / `DirectAnswerExecutor` 全部消费同一份契约；`strip_turn_context` 同步覆盖全部新标签。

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

- 已把 `turn_context.py` 升级为 `TurnContext` 模型/构建器：统一纳入 `long_term_memory / user_memory / user_goals / current_time`，section 以 `(kind, tag, text, source, max_chars, truncated)` 表示；按 `ConversationProfile.memory_scope` 过滤并保留 `<用户长期记忆>`/`<长期记忆>`/`<用户长期目标>` 标签（同步更新 `strip_turn_context` / `strip_empty_memory_blocks`）；
- 已把 ReAct/DeepThinking 的动态记忆/时间迁到用户消息（保持前缀缓存）；`ContextOrchestrator` 继续负责历史/摘要/预算，两者边界清晰；
- **已落地（随方案 B 补齐）**：`TurnContext.ledger()` 输出 section/丢弃原因元数据（不含正文），经 `ContextOrchestrator.merge_message_ledger_section()` 合并持久化到 `Message.context_ledger["turn_context"]`，同时写 debug 日志；
- 收益：立刻消除路径不一致、把目标从记忆文本拆成独立 section、为后续来源扩展提供骨架；风险主要在回归测试与缓存，范围可控。

### 方案 B（2026-12-18 已落地用户账户范围）：扩展新来源

- 已在方案 A 的 section 契约上接入（全部仅 `USER_ACCOUNT` 入口可见）：
  1. 活跃用户目标（方案 A 已有，作为独立 `user_goals` section）；
  2. 未完成工作项 / 临近日程（状态过滤 + 时间窗 + 相关性 + 配额）；
  3. 后台任务 / 定时任务最近结果（活动子任务 + 最近失败摘要，不注入 `result_payload` 原文）；
  4. 主动式动态（未读动态摘要，时间窗 + 相关性，不注入 payload 原文）；
  5. 当前会话工作台草稿进展（`video_draft`，按会话隔离，排除已出片）；
- 每个来源独立开关、独立字符上限、全局总字符预算、相关性门槛与时间窗；单源失败 fail-open 并写 dropped metadata；各入口可见性由 `ConversationProfile` 统一决定；
- 配置落 admin `global_control_config.turn_context`（默认/校验/30s 缓存/热更新失效）；`TurnContextSourceService` 只读既有权威服务/模型，不新建平行存储；
- 尚未完成：真实模型 AB 评测基线（token/延迟/缓存命中/任务正确率/隐私不泄漏），见第 6 节。

## 5. 结论

- **收益**：对“私人助理连贯性”（跨轮记得目标、待办、主动事件）与架构一致性有明显价值，且能修掉现有 ReAct/Deep 的动态上下文写 system 的缓存问题；**但它是跨模块中大型重构，不是 prompt 层小修**。
- **成本/风险**：token/延迟与缓存回归、跨模块测试面、隐私隔离是主要风险；必须分阶段、按 profile 过滤、带 context ledger 与评测基线推进。
- **建议**：方案 A 与方案 B（用户账户范围）已于 2026-12-18 落地并完成定向测试；后续按第 6 节补真实模型 AB 评测基线，并在未测前不放宽相关性门槛或扩大私有来源入口。应用运行时/外部调用方仍不读取这些私有来源。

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

- 方案 B 已把五类新来源接入用户账户入口；`AppRuntimeService` 仍没有私有来源/目标来源（默认空），应用运行时/调试/管理端不读取这些私有来源（隐私优先，`ConversationProfile.memory_scope` 双重过滤）。
- `build_subagent_resume_host` 的审批复活子代理仍不继承主对话记忆/目标（沿用「子代理 prompt 自包含」既有约定，见方法 docstring）；主链路派发的子代理已继承 `long_term_memory/user_memory/user_goals` 与 `turn_context_sections`。
- 尚未跑正式统计意义上的真实模型 AB 基线评测（多样本、缓存命中/任务正确率对照）；2026-12-18 已完成隔离临时账号的真实模型 A/B 冒烟（见第 8 节末）。

## 8. 方案 B 落地状态（2026-12-18）

- 核心：`TurnContext` 增加 `max_chars`/`truncated`、`TurnContextDrop`、`dropped`、`ledger()`；`TurnContext.build(extra_sections, dropped_sections)` 统一按固定顺序（长期记忆 → 用户长期记忆 → 用户长期目标 → 未完成事项 → 临近日程 → 后台任务 → 小钰动态 → 工作台进展 → 当前时间）、`ConversationProfile.memory_scope` 过滤、单 section 截断与 dropped 记录；`strip_turn_context` / `strip_empty_memory_blocks` 覆盖全部新标签。
- 新来源：`api/internal/service/turn_context_source_service.py`
  - `TurnContextSourceService.load_sources(account_id, conversation_id, query, entry_kind)`：非 `USER_ACCOUNT` 入口零查询短路；`TurnContextSourcePolicy` 集中处理意图提示 + 字符/词项重叠相关性（`terms()`/`is_relevant()`）；
  - `work_items`（WorkItemService 未终态项）、`schedules`（ScheduleTaskService 启用且 `next_run_at` 在窗口内的日程）、`background_tasks`（账号会话 TaskSession 运行中 + 最近失败 + ScheduleTask 最近失败）、`proactive_feed`（ProactiveFeedService 未读动态，窗口 + 相关性）、`workbench`（VideoDraftService 当前会话 draft/rendering/failed 草稿）；
  - 每源独立 try/except fail-open，按来源上限与 `total_max_chars` 裁剪，输出 section payload 与 dropped metadata。
- 配置：`global_control_config.turn_context`（`enabled`、五来源 `*_enabled`/`*_max_chars`、`max_items`、`window_hours`、`relevance_min_overlap`、`total_max_chars`）；`GlobalControlConfigService.get_turn_context()` 30s 缓存 + admin 更新即失效；前端 `GlobalControlConfigView.vue` 接入卡片与保存，i18n 中英同步。
- 全链路：`assistant_agent_service._chat_impl` 每轮只加载一次来源（澄清分支不注入新来源），`turn_context_sections` 透传 `AgentState`、`AgentTaskExecutor`、单/多 Agent 执行器、`DirectAnswerExecutor`、`SubagentHostContext` / `SubagentControlService`；`FunctionCallAgent` / `ReACTAgent` / `DirectAnswerExecutor` 构建 TurnContext 时带 extra sections；`AppRuntimeService` 状态默认空；
- 账本：`assistant_agent_service` 用 `TurnContext.build(...).ledger()` 合并写入 `Message.context_ledger["turn_context"]`（`ContextOrchestrator.merge_message_ledger_section`），不含正文。
- 测试：来源服务/核心/链路/配置矩阵覆盖（含 profile × 相关性矩阵、单源异常、时间窗、预算截断、ledger 无正文、目标拆分、ReAct/DirectAnswer/assistant/执行器/子代理透传）；后端定向 402 passed、Digest 单一权威/来源补丁测试 40 passed，前端全量 264 files/1431 tests + i18n parity 7 passed + `npm run build`（首屏守门通过）；容器内真实数据库 fetch 查询与 TurnContext 断言通过。
- 真实模型隔离账号 A/B 冒烟（2026-12-18，`/assistant-agent/chat/background` 真实 API + 真实模型，两账号独立造数并在完成后清理，禁用工具、单样本不是正式评测）：
  - A（`turn_context.enabled=True`）：ledger 含 `user_memory + work_items + schedules + background_tasks + proactive_feed + workbench + current_time`；回答覆盖五类来源、5/5 marker 命中；`latency=26.454s`、`poll_elapsed=61.009s`、`total_tokens=28473`；
  - B（`enabled=False`）：ledger 仅 `user_memory + current_time`，五来源 dropped=`disabled`；0/5 marker 命中，回答明确说其余类别看不到；`latency=17.655s`、`poll_elapsed=30.124s`、`total_tokens=28160`（单次样本，不作性能结论）；
  - 实测暴露并修复的第二路径：`DigestManager._fetch_tasks` 曾直接查询 PG `work_item`，导致关闭 `work_items` 开关后仍能从 `user_memory` 读到工作项；已删除该 PG 分支（活跃工作项唯一来源为 TurnContextSourceService），并排除当前会话刚创建的 `chat_run` 工作项（避免把本轮提问复述成待办）。
