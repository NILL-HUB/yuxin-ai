# 对话入口统一与安全分层实施计划

- 日期：2026-12-15
- 状态：**已完成（2026-12-15）**
- 关联：[架构设计](../prd/architecture-design.md)、[管理端 Agent API](../../api/admin-agents-api.md)、[进度与异步执行计划](2026-10-22-agent-progress-and-async-execution.md)
- 说明：本计划只覆盖「对话入口统一 / 入口 Profile 分层 / 安全边界 / 链路修复」；**用户端人格表达层与工作日志形态另案**（不在此计划内）。

## 1. 目标与非目标

### 目标

1. **一条对话运行底座**：所有带会话的对话入口共用「提交 → run → 帧日志 → 订阅/重连/停止/状态」能力，不再让各入口直连 SSE 生成器、各自拼事件流。
2. **入口 Profile 分层（同底座、不同政策）**：
   - `user_assistant`（首页/移动/widget/定时/短信/语音/邮件/审批续跑）：保留小钰人格与用户域规则；
   - `app_runtime`（我的应用 / Web App / 应用调试 / 提示词对比 / 微信 / OpenAPI / 合伙人分身 / A2A）：使用应用自身的 `preset_prompt`，**不注入小钰身份认知**；
   - `admin_agent`（管理端 Agent）：保持**工具化中性**提示词（权限、板块、自动化策略），**绝不注入用户端与系统身份认知**，权限/预算/审计域保持独立；
   - `developer_debug`（应用调试/管理端调试/提示词对比）：保持中性 + `technical` 调试面，不沾用户人设。
3. **消除应用运行时的多套编排实现**：WebApp / 微信 / OpenAPI / 分身 / A2A / 调试 共 5+ 处「建工具 → 建 Agent → 拼状态 → 跑流 → 落库 → 拼 SSE」的复制实现，收敛到 `AppRuntimeService` 的单一 runner（薄入口只保留 ACL / 身份解析）。
4. **修正已发现的链路断点**：
   - 外部入口队列（`app_debug` / `web_app` / `admin_debug`）没有被服务端派发：`DISPATCHABLE_ENTRY_KINDS = {"assistant_agent"}`，而前端全部 `enableClientDispatch: false`，队列项出队即被放回队首，永久滞留。
   - 管理端 Agent 对话未接 run/帧：直连 SSE 生成器，断线即丢进度、无重连/停止/状态；且 `/admin/chat-runs/*` 当前只校验「是管理员」，未校验管理员 Agent 会话的属主。

### 非目标

- 不合并数据库域：`admin_agent_*` 的会话/消息/run/预算/审计保持独立；用户域 `conversation/message` 与记忆命名空间保持独立。
- 不合并提示词内容：不重写 `admin_agent/*.yaml` 与 `assistant_agent_markdown_preset` 内容，只纠正**注入归属**与**出口**。
- 不改前后端 UI 形态；不合并计费/记忆策略；不新建第二套工具调度/审批/记忆检索。
- 不把管理端 Agent 的工具循环硬塞进 `FunctionCallAgent`：其与用户域隔离是安全设计（见 §6），本计划只统一运行底座与公共能力。

## 2. 现状核对（2026-12-15 实测）

### 2.1 入口矩阵

| 入口 | 前端调用 | 路由 / 触发 | 执行链 | 已接 run/帧 | 提示词/人设 | 问题 |
|---|---|---|---|---|---|---|
| 首页助手 / 移动 Web / App / 桌面 widget | `shared/services/assistant-agent.ts` | `/assistant-agent/chat`（+ background） | ChatRunDispatch(`assistant_agent`) → `run_assistant_agent_chat` → `AssistantAgentService.chat` → executors / `FunctionCallAgent` | ✅ | 小钰身份认知 + 用户域规则 | 用户端表达层另案；此链本身已收口 |
| 我的应用 | `user/services/my-apps.ts` | `/my/apps/<id>/chat` | dispatch(`app_debug`) → `run_external_chat` → `AppDebugService.debug_chat(skip_owner_check)` | ✅ run，❌ 队列派发 | 应用 `preset_prompt` | 复用调试实现；队列滞留（见 2.3） |
| Web App 分享页 | `shared/services/web-app.ts` | `/web-apps/<token>/chat` | dispatch(`web_app`) → `WebAppService.web_app_chat`（**独立再实现一份编排**） | ✅ run，❌ 队列派发 | 应用 `preset_prompt` | 与 debug/web_app 代码复制；队列滞留 |
| 管理端应用调试 | `PreviewDebugChat.vue`（adminMode） | `/admin/apps/<app_id>/conversations` | dispatch(`admin_debug`) → `debug_chat_for_admin` → `debug_chat` | ✅ run，❌ 队列派发 | 应用草稿 `preset_prompt`（中性，`technical` 展示） | 队列滞留（admin queue 入队 `entry_kind=admin_debug`） |
| 应用调试（应用所有者） | `PreviewDebugChat.vue` | 应用调试路由 | `AppDebugService.debug_chat`（经 orchestrator 走 executor 或 `stream_agent_events`） | 视入口 | 应用草稿 `preset_prompt` | 与 web_app/wechat 同样重复装配 |
| 提示词对比（用户/管理端） | `shared/services/app.ts` / `admin-apps.ts` | `/apps/<id>/prompt-compare/chat`、`/admin/apps/<id>/prompt-compare/chat` | `AppDebugService.prompt_compare_chat[_for_admin]` → `stream_agent_events` | ❌ 直连 SSE | 应用临时 `preset_prompt` | 未接 run；无统一重连/停止/状态 |
| 管理端 Agent | 移动端 `MobileAdminChat.vue`（`shared/services/admin-agents.ts`） | `/admin/agents/<id>/chat` | `AdminAgentChatService.chat`（手写工具循环 + 自有 SSE） | ❌ 直连 SSE | `admin_agent/*.yaml` 工具化提示词（好消息：无小钰人设） | 无 run/重连/停止/状态；安全域正确但底座缺位 |
| 微信公众平台 | `WechatService._thread_chat` | 微信回调 | 自建工具 + `create_runtime_agent` + 自跑流 | ❌ | 应用 `preset_prompt` | 再复制一份装配 |
| OpenAPI | `/openapi/chat` | `OpenAPIService.chat` | 自建工具/Agent/状态/流 | ❌ | 应用 `preset_prompt` | 再复制一份装配 |
| 合伙人分身 | `/personas/<id>/chat` | `PersonaRuntimeService.invoke` → `_run_agent` → `create_runtime_agent` + `agent.invoke` | ❌（同步非流式） | 分身/应用 `preset_prompt` | 再复制一份装配 + 自有 `persona_call` 账本 |
| 公开 Agent A2A | A2A 端点 | `public_agent_a2a_service` → `create_runtime_agent` + `invoke/astream` | ❌ | 应用 `preset_prompt` | 再复制一份装配 |
| 邮件回复 | `proactive_email_service._trigger_agent` | worker 内 `run_service.create` + `run_assistant_agent_chat.delay` | `AssistantAgentService.chat` | ✅（手工建 run，未走 dispatch） | 小钰 | 与 HTTP 提交路径两套元数据拼装 |
| 短信回复 / 实时语音 / 审批续跑 / 定时任务（assistant） | 服务内 | `AssistantAgentService.chat` 直调 | ✅ 同一执行服务 | 非 HTTP 流，直调服务 | 小钰 | 可接受（同一执行服务），但入口元数据各自拼 |
| 定时任务（admin_agent_chat） | 管理端任务 | `schedule_execution_service._run_admin_agent_chat` → `AdminAgentChatService.chat` | ✅ 同 admin 服务 | — | admin 提示词 | 与交互式 admin 对话走同一服务，可保留 |
| 旧 `/api/async/chat/completion`、`/async/chat/completion` | 无前端调用 | `chat_routes.py` → `stream_agent_events_async` | 旧直连流 | ❌ | 应用 | 疑似遗留入口；本计划核查后下线或归并 |
| `/ai/chat`、`/ai/openapi-schema-chat`、`/ai/mcp-schema-chat` | 管理端编辑器 | `user_routes_9.py` | 配置辅助 LLM（非会话 Agent） | — | 无 | **不属于对话入口**，不纳入统一（文档中注明） |

### 2.2 已经统一的部分

- **HTTP 主入口的 run 底座**：`ChatRunDispatchService.dispatch` + `ChatRunService`（帧日志 / 断线重放 / `after` 游标 / 停止 / 活动 run 查询）已覆盖 `assistant_agent`、`app_debug`、`admin_debug`、`web_app` 四类入口；`run_external_chat` 按 `entry_kind` 调既有生成器。
- **用户端执行服务**：首页/移动/widget/定时(assistant)/短信/语音/审批续跑/邮件 均落到 `AssistantAgentService.chat`（唯一用户域编排）。
- **前端对话基础设施**：用户侧 HTTP 入口共用 `assistant-agent.ts`、`chat-stream.ts`、`useExternalRunStream`、`AiMessage` 等。
- **工具执行**：`invoke_tool` + 工具运行时（含 admin board 工具循环也使用 `invoke_tool`）已单一权威。

### 2.3 真实断点（必须修）

1. **外部入口队列派发断链**：
   - `api/internal/service/chat_run_dispatch_service.py`：`DISPATCHABLE_ENTRY_KINDS = {"assistant_agent"}`（注释仍写「debugger/web_app 在 run 化完成后加入」，已过期）。
   - `chat_queue_service.enqueue` 接受 `app_debug` / `web_app` / `admin_debug`；`_infer_queue_entry_kind`（`schedule_assistant_routes.py:276`）按会话 `invoke_from` 分别推断出 `app_debug`/`web_app`；管理端队列路由（`admin_routes_1.py:893`）直接入队 `admin_debug`。
   - 前端所有 run 化入口（`HomeView`、`MobileChat`、`IndexView`、`MyAppChatPanel`、`PreviewDebugChat`）均设 `enableClientDispatch: false`。
   - 结果：`dispatch_next_from_queue` 弹出非 `assistant_agent` 的队首 → 不在白名单 → `push_front` 放回并返回 `None`，永远无人派发。
2. **管理端 Agent 对话未 run 化**：`/admin/agents/<id>/chat` 直接 `_sse_response(AdminAgentChatService.chat(...))`；断线/刷新即丢流，无 run 状态、无停止/重连；移动端 `chatAgent` 只认 `ssePost`。
3. **外部入口队列语义与主入口不一致**：`run_external_chat` 注释「最小闭环」不含邮箱回复/工作项/断点续跑/后台唤醒（这些能力是否需要按入口评估，但框架差异显式登记）。
4. **管理端 run 订阅鉴权粒度不足**：`/admin/chat-runs/<run_id>` 只校验管理员身份，没有校验「该 run 属于当前管理员」；接入 owner 隔离的 admin Agent 前必须先补属主校验（`admin_debug` 仍按管理员+应用权限放行）。

### 2.4 多套编排（重复实现）

- **应用运行时装配（5+ 份）**：`AppDebugService.debug_chat`、`WebAppService.web_app_chat`、`WechatService._thread_chat`、`OpenAPIService.chat`、`PersonaRuntimeService._run_agent`、`public_agent_a2a_service` 各自完成：
  `conversation/message 创建 → 附件预处理 → 历史/长期记忆 → 记忆召回 → 工具装配 → AgentConfig 构造 → agent.stream/invoke → 事件/帧 → 落库 → 状态收口`。
  虽然 `create_runtime_agent` / `build_runtime_tools_for_config` 已被复用，但外围仍是复制粘贴，改一处（附件/记忆/停止/进度）要追 6 个文件。
- **管理端 Agent 链路**：`AdminAgentChatService` 手写 `LLM ⇄ 工具` 循环、自有 SSE 枚举与帧格式、自有 `admin_agent_*` 会话/消息/run/记忆/预算；与用户域隔离是**有意的安全边界**，但其 transport/停止/状态/订阅仍与 run 底座平行。
- **入口元数据/提交**：邮件 worker 手工 `run_service.create` + `run_assistant_agent_chat.delay`；HTTP `_create_chat_run` 另有一套；其它通道直调 `AssistantAgentService.chat`。附件/entry_kind/device/reasoning_effort 拼装规则多处重复。

## 3. 目标架构

```text
前端 / 渠道（Web、移动、widget、邮件、短信、语音、定时、管理端、调试）
        │
        ▼
ChatRunDispatchService（唯一提交入口：entry_kind + profile）
        │  run_id
        ▼
ChatRunService（唯一运行底座：状态 / 帧日志 / 重订阅 / 停止 / 活动 run / 队列）
        │
        ├─ user_assistant  → AssistantAgentService.chat（Conductor / executors / 小钰人格）
        ├─ app_runtime      → AppRuntimeService.run_turn / invoke_turn（应用 preset，中性）
        ├─ admin_agent      → AdminAgentChatService（admin 工具化提示词 + 权限/预算/审计）
        └─ developer_debug  → AppRuntimeService（应用草稿 preset，technical 展示）
```

### 3.1 `ConversationProfile` 单一权威

新增声明式注册表（建议 `api/internal/core/agent/conversation_profiles.py`），按 `entry_kind` 定义：

| Profile | 适用入口 | 提示词策略 | 记忆域 | 工具域 | 计费 / 预算 | 事件词表 |
|---|---|---|---|---|---|---|
| `user_assistant` | 首页、移动、widget、定时(assistant)、短信、语音、邮件、审批续跑 | **小钰身份认知 + 用户域规则** | 用户账号 | 用户工具池 | 现有用户计费 | `QueueEvent`（`agent_progress` 等） |
| `app_runtime` | 我的应用、Web App、微信、OpenAPI、分身、A2A | 应用 `preset_prompt`（**不注入身份认知**） | 应用归属/调用者策略 | `build_runtime_tools_for_config` | 现有应用计费 / 自有账本 | `QueueEvent` |
| `admin_agent` | `/admin/agents/<id>/chat`、admin 定时任务 | `admin_agent/*.yaml`（**工具化中性**） | 管理端 `admin_agent` 主体 | 仅授权板块（board tools） | `AdminAgentBudgetGate` + admin 审计 | `AdminAgentChatEvent`（保持不变） |
| `developer_debug` | 应用调试、管理端调试、提示词对比 | 应用草稿 `preset_prompt`（中性，`technical`） | 调试召回策略（不变） | 应用运行时工具 | 不变 | `QueueEvent` |

**硬不变量（守卫测试）：**
- `admin_agent` / `developer_debug` 的 system prompt **绝不含**小钰身份认知、`系统身份认知准则`、`_get_system_knowledge_context` 的结果；`admin_agent` 提示词不得出现用户域规则/人格段落。
- `admin_agent` 工具的权限交集、自动化策略、预算闸门、审计与 `admin_agent_*` 持久化不经由用户域服务；入口只允许管理员 token + 属主校验。
- 用户端人格只由 `user_assistant` profile 注入；其它 profile 的「工具化中性」是产品要求而非遗漏。

### 3.2 运行底座统一

- `ChatRunDispatchService.dispatch` 支持 `app_debug` / `web_app` / `admin_debug` / `admin_agent`（必要时 `prompt_compare`）；`DISPATCHABLE_ENTRY_KINDS` 与可派发种类单一来源。
- `run_external_chat` 继续按 `entry_kind` 调既有生成器（**业务逻辑不改**），将 `AdminAgentChatService.chat` 纳入同一消费流；事件名保留 `AdminAgentChatEvent`（前端契约兼容），帧日志/重连/停止由 `ChatRunService` 统一提供。
- Admin run 鉴权：run status 记录 `owner_scope`（`admin:<id>` 或 `app:<id>`）；`/admin/chat-runs/*` 对 `admin_agent` run 追加「当前管理员是发起人/会话属主」校验。
- 队列：`dispatch_next_from_queue` 按 `entry_kind` 派发全部 run 化入口；保留「非 run 化入口放回队首」的扩展位（但当前没有）。
- （P4 可选）新增 `ChatTurnSubmitter` 统一 HTTP / 邮件等提交：入参标准化（附件/设备/reasoning_effort/entry_kind/entry_payload）和 run 元数据同源；其它渠道继续直调 `AssistantAgentService.chat`（同一执行服务，不是重复实现）。

### 3.3 应用运行时单一 runner

在 `AppRuntimeService` 增加：
- `run_turn(...)`：输入已校验的 `draft_app_config`、`account`、`query`、附件/历史/记忆/入口上下文 → 复用现有 `build_runtime_tools_for_config` + `create_runtime_agent` + 状态构造 + `agent.stream` + 帧输出；返回统一事件迭代器。
- `invoke_turn(...)`：同步结果版（供分身/A2A/微信非流式/OpenAPI 非流式复用）。
- 入口服务只保留：归属校验、会话/消息落库、入口特有路由决策（如有）、调用 runner、错误映射。
- 迁移顺序：`web_app_service` → `wechat_service` → `openapi_service` → `prompt_compare_chat` → `persona_runtime_service` / `public_agent_a2a_service` → `app_debug_service` 的非编排分支；每迁一个补一组回归测试并删旧代码（离线开发模式禁止留兼容分支）。
- 保留 `UserMemory` / 附件 / 停止 / 进度等已有公共函数，不另建第二套。

## 4. 分阶段任务（每阶段独立提交，TDD）

### Phase 0 — 队列派发断链止血（小、立即价值）
- 将 `DISPATCHABLE_ENTRY_KINDS` 收敛为显式映射（`assistant_agent`、`app_debug`、`web_app`、`admin_debug`），修正过期注释。
- 补测试：对每种队列 `entry_kind` 验证 `dispatch_next_from_queue` 会调 `dispatch` 且不会 `push_front` 回队；未知 kind 仍回队首并返回 `None`。
- 真机/集成验证：管理端调试会话连续提交两条，确认第二条由服务端派发；我的应用/Web App 同口径。
- 同步修正 `docs/prd/architecture-design.md` 对话排队一节（外部入口派发已支持）。

### Phase 1 — `ConversationProfile` 注册表与人格隔离守卫
- 新增 profile 注册表（entry_kind → surface/prompt_policy/memory_scope/tool_domain/billing/event_vocab），各处装配调用读取注册表；不改变现有行为。
- 新增守卫测试：
  - user assistant 构建的 prompt 含小钰身份认知（回归现有行为）；
  - admin agent / app debug / admin debug / app runtime 的 prompt **不含**小钰身份认知、`身份认知` 文本、`_get_system_knowledge_context`；
  - admin agent prompt 来自 `admin_agent` 分类，仅暴露授权板块。
- 可选：run status 增加 `profile` 字段便于观测（不影响前端）。

### Phase 2 — 管理端 Agent 对话 run 化（保持安全域）
- 路由 `/admin/agents/<id>/chat`：改为创建 run（`entry_kind=admin_agent`，owner=当前管理员），返回 `iter_frames`；移动端帧格式/事件名保持不变。
- `run_external_chat` 支持 `admin_agent`，调用 `AdminAgentChatService.chat`；run 收口后可复用会话队列派发（admin agent 暂无队列入口，留扩展位）。
- `/admin/chat-runs/<run_id>`、`/stream`、`/stop`：对 `admin_agent` run 加属主校验；停止联动 admin 会话/预算/运行台账。
- 测试：非属主管理员订阅/停止被拒；SSE 事件与旧契约一致；预算闸门/审计仍生效；断线重连可回放帧；`AdminAgentChatService` 未被用户域函数污染（导入面/提示词断言）。
- 文档：`docs/api/admin-agents-api.md` 更新 `/chat` 的 run 语义与状态/frames 端点。

### Phase 3 — App 运行时单 runner 收敛
- 新增 `AppRuntimeService.run_turn / invoke_turn`（基于既有 `build_runtime_tools_for_config`、`create_runtime_agent`、帧序列化），先迁 `WebAppService.web_app_chat`，再迁微信/OpenAPI/提示词对比/分身/A2A/调试非编排分支。
- 每个迁移任务：保留入口归属/权限、消息落库、计费/账本、附件/记忆语义；删除旧复制代码，不留兼容分支（遵循离线开发模式）。
- 守卫测试：抽查各入口 `tools`/`agent_class`/`preset_prompt`/`AgentConfig.user_id`/`invoke_from`/`execution_target` 与迁移前一致；入口权限（跨账号、越权 token）仍拒绝。
- 把 `prompt_compare_chat`、`openapi`、`wechat`、`persona`、`a2a` 的回归用例纳入统一测试文件。

### Phase 4 — 入口提交统一（按审核意见可缩范围）
- 引入 `ChatTurnSubmitter`（或并入 `ChatRunDispatchService.dispatch` 的请求标准化层），统一 HTTP / 邮件回复 /（可选）定时、语音、短信的 run 元数据拼装与附件透传；删除邮件 worker 里手工 `run_service.create` 的重复逻辑。
- 不改变各渠道的响应方式（SSE 仍 SSE；短信/语音仍是同步拿结果）。

### Phase 5 — 文档、契约、观测、清理
- 更新 `docs/prd/architecture-design.md`（入口矩阵/run 化/Profile）、`docs/prd/modules/03-orchestration-infra.md`（对话入口一致性）、`docs/api/admin-agents-api.md` 等。
- 若有路由增删：`python api/scripts/api_contract.py generate` + `check`（0 硬失败）。
- 清理：删除过期注释（`DISPATCHABLE_ENTRY_KINDS` 阶段说明）；核查旧 `/async/chat/completion` 调用方后下线或收编；`/ai/*` 辅助接口在文档标注「非对话入口」。
- 回归：按仓库规则运行 `python -m graphify update .`。

## 5. 验收矩阵

| 维度 | assistant_agent | app_runtime（含 web_app/my apps） | admin_debug / developer_debug | admin_agent |
|---|---|---|---|---|
| 入口唯一提交 | `ChatRunDispatchService` | `ChatRunDispatchService` | `ChatRunDispatchService` | `ChatRunDispatchService` |
| run 状态 / 重连 / 停止 | ✅ | ✅ | ✅ | ✅（新增；属主校验） |
| 队列自动派发 | ✅ | ✅（修复后） | ✅（修复后） | 暂无队列（扩展位） |
| 小钰人格注入 | ✅ | ❌ | ❌ | ❌ |
| 工具化中性提示词 | 不适用 | ✅ | ✅（`technical`） | ✅ |
| 权限 / 预算 / 审计隔离 | 用户域 | 应用域 | 管理员+应用 | admin 域独立 |
| 多套编排删除 | — | WebApp/微信/OpenAPI/分身/A2A/调试收敛 | 调试复用 runner | admin 循环保留为 profile executor |

回归门槛：
- 后端相关单测（queue dispatch / profiles / admin run auth / 各入口迁移回归）全绿；
- 真机（本机 dev 或测试环境）逐入口跑一轮最小对话 + 断线重连 + 停止（至少 assistant / web_app / admin_debug / admin_agent 各一条）；
- 前端既有测试（`use-chat-queue`、`PreviewDebugChat`、`MobileAdminChat` 相关）通过；API contract check 无硬失败；
- 管理端/开发者端提示词守卫断言生效（无小钰身份、无用户域规则）。

## 6. 关键决策与风险

1. **管理端 Agent 的工具循环不并入 `FunctionCallAgent`**：`AdminAgentChatService` 明确拒绝用户域依赖（`AgentConfig + account/app 上下文 + 知识库/记忆/确认流`）——这是安全边界而非重复代码。统一的是 run 底座、帧控制、工具运行时（已共享 `invoke_tool`）、记忆召回公共能力；其循环保留为 `admin_agent` 的 profile executor，并通过守卫测试防止用户域渗入。
2. **不跨域合并数据表**：用户 `message`/`conversation`、应用 `app` 域、`admin_agent_*` 表各守其域；统一在行为层而非表结构层，避免用户域语义泄漏到管理端。
3. **事件词表按 profile 保留**：用户/应用入口沿用 `QueueEvent`（前端进度卡体系）；admin 沿用 `AdminAgentChatEvent`，由 run 帧日志原样承载。统一的是传输与生命周期，不是强行统一所有事件名（避免破坏管理端前端与审计契约）。
4. **风险**：WebApp/微信/OpenAPI 迁到 runner 时行为差异（记忆提示、附件、停止、状态落库）；每迁一个入口用回归断言兜底，必要时按入口保留薄包装而非修改 runner 内部语义。
5. **待审核决策**：
   - `prompt_compare` 是否需要 run 化（多 lane 对比，当前直连 SSE）——建议先复用 runner，run 化放 P4；
   - 旧 `/async/chat/completion` 是否下线（仓内未发现调用方，需确认没有外部/测试依赖）；
   - `admin_agent` 在桌面管理端是否已有对话页（当前仅见移动端 `MobileAdminChat.vue`；统一后如补桌面页复用 run 接口）。

## 7. 主要落点文件

- 运行底座：`api/internal/service/chat_run_dispatch_service.py`、`chat_run_service.py`、`api/internal/task/chat_run_tasks.py`、`api/internal/task/assistant_agent_tasks.py`
- 入口路由：`api/app/http/schedule_assistant_routes.py`、`apps_routes.py`、`admin_routes_1.py`、`admin_routes_7.py`、`persona_routes.py`、`user_routes_9.py`
- 应用运行时：`api/internal/service/app_runtime_service.py`、`app_debug_service.py`、`web_app_service.py`、`wechat_service.py`、`openapi_service.py`、`persona_runtime_service.py`、`public_agent_a2a_service.py`
- 管理端：`api/internal/service/admin_agent_chat_service.py`、`admin_agent_prompt_service.py`
- 用户域：`api/internal/service/assistant_agent_service.py`（仅 Profile/提交接入，不改表达层）
- 测试：新增 `api/test/.../test_conversation_entry_unification.py`、profile 守卫、admin run 鉴权、队列派发；更新各入口既有测试
- 文档：`docs/prd/architecture-design.md`、`docs/prd/modules/03-orchestration-infra.md`、`docs/api/admin-agents-api.md`、本计划归档/更新

## 8. 实施结果（2026-12-15，已完成）

- 提交：`be465868`（计划）、`0e45e4bb`（Phase 0）、`460f3fc3`（Phase 1）、`aa41b8de`（Phase 2）、`a3dce807`（Phase 3）、`cd133799`（Phase 4）、本文件归档提交（Phase 5）。
- **Phase 0**：`DISPATCHABLE_ENTRY_KINDS` 补齐 `app_debug` / `web_app` / `admin_debug`；`ChatRunDispatchService.dispatch` 改用 `celery_app.send_task` 并校验 task_id、失败将 run 收口为 failed。测试：`test_chat_run_dispatch_service.py` / `test_file_urls_attachment_wiring.py` 24 项通过。
- **Phase 1**：新增 `ConversationProfile` 注册表（仅 `user_assistant` 允许小钰身份认知；管理端/开发者端工具化中性）；队列派发白名单与 `invoke_from→entry_kind` 由注册表派生；新增人格隔离守卫测试（源码守卫 + admin YAML 不含人格 + 用户端人格保留）。测试 24 项通过。
- **Phase 2**：`/admin/agents/<id>/chat` 改走 `admin_agent` run + 帧订阅（事件名保持 `AdminAgentChatEvent`；worker 侧按管理员当前状态/角色实时重算权限，`cancel_check` 支持停止）；`/admin/chat-runs/*` 对 `admin_agent` run 加属主校验；补 `/admin/chat-runs` 的 `admin:access` 权限映射；run 帧消费支持仅 conversation_id 帧与 answer 事件。测试 73 项通过（含新属主/RBAC 用例）。
- **Phase 3**：`AppRuntimeService` 提供公共 runner 构造块（`apply_governance_tool_subset` / `build_agent_state` / `accumulate_agent_thought` / `build_agent_thought_payload` / `format_agent_event_frame` / `iter_agent_stream`）；WebApp / 微信 / OpenAPI 统一走 `create_runtime_agent` 与共享流帧/状态；删除 4 份 governance 工具提取复制；分身与公开 A2A 改用统一 AgentState/流帧并删除重复 `create_runtime_agent`。测试：应用运行时 / WebApp / OpenAPI / 微信 / A2A 共 59 项通过。
- **Phase 4**：`ChatRunDispatchService.build_task_payload` + `send_run_task` 统一任务 payload 与投递（HTTP 主入口 / 队列 / 邮件 / 后台唤醒 / 工作项恢复）；删除邮件/唤醒/工作项的手工 `run_service.create + .delay()`。Phase 4 定向测试 72 项通过（4 项 proactive_email 测试因本机 Python 环境缺 `bleach` 模块失败，与改动无关）。
- **Phase 5**：架构文档、模块文档、管理端 API 文档与导航同步；`python api/scripts/api_contract.py check` → `OK`（仅既有 7 条 `PARAMS_INCOMPLETE` 告警）；计划归档至 `docs/archive/superpowers-plans/`。
- **已知/后续**：
  - `test_persona_integration.py` 4 项失败源于既有测试夹具 `_create_account` 未填 `user_no`（两条空值撞 `account_user_no_uidx` 唯一约束），与本次改动无关；
  - `prompt_compare` 仍直连 SSE（已复用 `stream_agent_events` 公共 runner，未单独 run 化）；
  - 旧 `/async/chat/completion` 保留待外部依赖核查后决定下线；
  - 管理端移动端对话接口已 run 化，但前端尚未接断线自动重连 UI（`/admin/chat-runs/<run_id>/stream` 已可用）。
