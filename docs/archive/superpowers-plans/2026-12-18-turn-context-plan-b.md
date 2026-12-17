# TurnContext 方案 B：新上下文来源接入实施计划（2026-12-18）

> 状态：已获用户授权（“AB方案都做完测好”），按本计划实施。方案 A 已于 2026-12-18 提交 `50646ac5`。

## 1. 目标

在方案 A 的 `TurnContext` 契约上接入用户侧新来源，全部经唯一装配入口 `TurnContext.build()`，满足：

- **来源**：活跃用户目标（方案 A 已有，保持）、未完成工作项/待办、临近日程、后台任务/定时任务最近结果、主动式动态（小钰动态）、当前会话工作台草稿进展；
- **入口策略**：所有个人来源仅 `ConversationProfile.memory_scope == USER_ACCOUNT` 可见；应用运行时/开发者调试/管理端不注入私有来源（`ConversationProfile` 仍是可见性单一权威）；
- **独立可控**：每个来源独立开关与字符上限、全局总上限、相关性门槛与时间窗，配置落在 admin `global_control_config` 的 `turn_context` section（管理员可编辑 + 运行时读取）；每个来源 fail-open，单源异常不影响对话；
- **相关性闸门**：默认不向无关查询（如新闻/闲聊）塞入任务/日程/动态；使用集中式 `TurnContextSourcePolicy`（意图提示 + 词项重叠，不散落 `if query contains`）；
- **可观测**：`TurnContext` 提供 section 及丢弃原因 metadata ledger，并写入 `Message.context_ledger["turn_context"]`（合并既有 ContextLedger），不含原文；
- **缓存前提**：动态来源仍写入当前用户消息，system 保持稳定；不新增 system 动态内容。

## 2. 实施步骤

1. **核心 `turn_context.py`**
   - `TurnContextSection` 增加 `max_chars` / `truncated`；
   - `TurnContext.build()` 支持 `extra_sections`（dict/dataclass，按 kind 白名单与 `ConversationProfile.memory_scope` 过滤）、固定顺序、按 `max_chars` 截断、记录 `dropped`；
   - 新增 `TurnContextDrop`、`ledger()`（sections + dropped + entry_kind，无正文）；`trace()` 保持向后兼容；
   - `strip_turn_context` / `strip_empty_memory_blocks` 覆盖新标签（`未完成事项`、`临近日程`、`后台任务`、`小钰动态`、`工作台进展`）。
2. **新来源服务 `internal/service/turn_context_source_service.py`**
   - 集中式 `TurnContextSourcePolicy`：查询意图提示 + 字符/词项重叠相关性；`window_hours`、`max_items`、`relevance_min_overlap`、`total_max_chars`；
   - 各来源 provider（只读既有权威，禁止第二套写模型）：
     - `work_items`：`WorkItemService.list_for_account` 未终态/需处理项（状态中文标签）；
     - `schedules`：`ScheduleTaskService` 启用中且 `next_run_at` 落在未来窗口的日程；
     - `background_tasks`：账号会话下 `TaskSession` 运行中/最近失败 + `ScheduleTask` 最近失败摘要（只标题/摘要，不 payload 原文）；
     - `proactive_feed`：`ProactiveFeedService.list_items` 未读动态，时间窗 + 相关性过滤；
     - `workbench`：当前会话 `VideoDraft` 草稿/渲染中/失败进展（会话隔离）；
   - 每源独立 try/except fail-open；输出已裁剪文本与 section metadata；返回 `(sections, dropped, ledger_meta)`。
3. **配置与 admin**
   - `GlobalControlConfigService` 增加 `turn_context` 默认 section 与字段白名单校验、30s 缓存 `get_turn_context()`、更新即失效；
   - 前端 `GlobalControlConfigView.vue` 增加 turn_context 卡片与保存、导航/搜索关键词、中英文 i18n 键与 parity。
4. **全链路透传**
   - `assistant_agent_service._chat_impl` 每轮只加载一次来源（澄清分支不注入新来源），传 `turn_context_sections` 到直答/单 Agent/多 Agent；
   - `AgentState.turn_context_sections`、`AgentTaskExecutor`、`SingleAgentExecutor`、`MultiAgentExecutor`、`SubagentHostContext`、`SubagentControlService`、`DirectAnswerExecutor` 全链透传；
   - `FunctionCallAgent` / `ReACTAgent` 构建 TurnContext 时带 extra sections；Deep 继承；`DirectAnswerExecutor` 同步；`AppRuntimeService` 构造状态默认空（应用入口无私有来源）；
   - 在 `assistant_agent_service` 以 `TurnContext.build(...).ledger()` 合并持久化到 `Message.context_ledger["turn_context"]`（失败静默）。
5. **测试（边做边测）**
   - 核心：extra sections 顺序/入口过滤/未知 kind 丢弃/截断/`dropped`/`ledger()`/strip 新标签；
   - 来源服务：各源加载、时间窗、相关性 gate、单源故障 fail-open、总预算截断、入口非用户态零查询、为空时不产生空 section；
   - 链路：DirectAnswer/FunctionCall/ReAct 携带 extra sections；assistant service 传递 + ledger 持久化；executor/subagent host 透传；
   - 配置：默认值/校验/缓存失效；前端 GlobalControlConfigView 相关测试与 `parity.spec.ts`、`npm run build`；
   - 矩阵：`intent × profile × source` 的隐私/相关性/预算覆盖。
6. **文档与交付**
   - 更新 `docs/prd/modules/03-orchestration-infra.md`、`docs/research/turn-context-unification-assessment.md`（方案 B 落地状态与未做边界）、`docs/README.md`；
   - `python -m graphify update .`；中文 commit（显式文件清单）；重启后端容器并验证容器内 TurnContext/来源 service 与 API/UI 健康。

## 3. 验收标准

- 无关查询（如“今日新闻”）不注入工作项/日程/主动动态；相关查询注入且受各自上限/总上限约束；
- `web_app` / `app_debug` / `admin_agent` 即使传入 candidate sections 也被 `TurnContext` 过滤且来源服务直接零 DB 查询；
- 任一来源抛异常其余来源照常工作并写入 dropped metadata；
- 所有新增透传字段有测试覆盖，前端 i18n parity 通过；
- 架构文档与索引同步且无“未实施”误标（除明确列出的后续边界）。
