# 管理员 Agent 自动化工作台：完整调研

日期：2026-11-06
状态：调研完成（方案已于 2026-11-06 全量落地，见实施计划）
范围：管理端 Agent 自动化现状、缺口、目标形态、移动端管理员能力

## 1. 结论摘要

1. 管理端 Agent 已是**独立完整子域**：独立表 `admin_agent`、独立会话、独立执行身份
   `AdminAgentPrincipal`、独立 SSE 对话、权限三重交集、预算闸门、变更草稿。
2. 但入口严重割裂：Agent 本体、Agent 提案、自进化、定时任务、记忆、审批散落在
   **5 个侧边栏分组**；没有「工作台」、没有统一审批中心、没有运行记录中心。
3. 执行面过窄：可下放约 85 个权限，实际只有 **2 个板块 / 6 个动作 / 5 个可执行权限码**
   （builtin_tool 的 list/update_enabled/update_metadata，schedule_task 的
   list/create/delete）。Agent 不能直接调用 admin HTTP API。
4. 管理端定时任务挂在 `platform` 账号下：WorkItem、通知、推送、并发额度都在用户域，
   管理员在后台**看不到**自己 Agent 的无人值守结果。
5. 管理端没有统一审批：Agent 提案、工具提案、工作流版本、Agent 变更草稿、机密记忆
   确认是五套独立入口；草稿 apply/rollback 不写审计、非原子；创建草稿不通知。
6. 移动端完全没有管理员分支：无 admin 移动壳、无 admin 审批、无 admin 推送；
   `/admin` 在手机上因固定 252px 侧栏不可用。
7. 存在必须先修的 P0 安全/正确性断链：MCP 工具未按 `granted_permissions` 过滤、
   Agent 可跨管理员列出/删除定时任务、草稿 apply 绕过执行审计。

## 2. 现状盘点

### 2.1 管理端 Agent 数据模型

| 表 | 关键字段 | 说明 |
|---|---|---|
| `admin_agent` | `owner_admin_user_id`、`name`、`prompt_key`、`builtin_key`、`granted_permissions` JSONB、`automation_policy` JSONB、`budget_config` JSONB、`enabled` | 只归属创建者，无共享/转移 |
| `admin_agent_conversation` | `admin_agent_id`、`admin_user_id`、`title`、`is_deleted` | 对话元数据 |
| `admin_agent_message` | `role`、`content`、`tool_calls` JSONB | 只有消息，无 run 状态/耗时/token/错误 |
| `schedule_task` / `schedule_task_run` | `admin_agent_id`、`task_type`（`admin_agent_chat` / `admin_agent_execution`）、`owner_type`、`run.status` | 定时任务已有绑定能力 |
| `policy_change_draft` | `impact.agent_id`（JSONB）、`status` pending/applied/rolled_back | 管理端唯一「审批」载体 |
| `audit_log` | `actor_type=agent`、`agent_id`、`admin_user_id`、action | 有 Agent 审计，但筛选维度不足 |
| `user_memory` | `owner_type=admin`、`owner_admin_user_id`、`owner_agent_id` | Agent 记忆复用记忆系统 |
| `admin_user` / `admin_session` | 无手机号、无设备表、无 refresh token | 移动端管理员认证基础薄弱 |

### 2.2 权限与执行链

- 生效权限 = 管理员实时权限 ∩ `granted_permissions` ∩ 可下放白名单
  （`internal/core/admin_agent_authorization.py`）。
- 执行链：
  - 对话：`AdminAgentChatService.chat`（LLM ⇄ 工具循环，最多 6 轮，SSE）。
  - 单动作：`AdminAgentExecutionService.run` → `BoardToolExecutor`；
    `supervised` 写动作 → `policy_change_draft`，`autonomous` 直接执行。
- 已登记板块动作（`internal/core/admin_agent_boards.py`）：

| 板块 | 动作 | 权限 |
|---|---|---|
| builtin_tool | list / update_enabled / update_metadata | `builtin_tool:read/update` |
| schedule_task | list / create / delete | `schedule_task:read/create/delete` |

- MCP：无条件装配全局 `ASSISTANT_MCP_BINDINGS`，未按 Agent 权限过滤；
  principal token 已签发但仓库内无消费方。
- 不支持：API 工具、CLI、Skill、知识库检索、文件、浏览器、桌面控制、代码执行。

### 2.3 管理端前端入口

- 侧边栏 5 个分组承载 Agent 相关入口：
  - 资源编排：应用/工作流/组件/系统知识库/API 工具/MCP/CLI/Skills/定时任务
  - 资源运营：商店
  - 池治理：池治理、管理端 Agent、Agent 提案、工具目录/提案、模型池
  - 观测中心：路由日志/质量、任务质量、审计、Agent 自进化
  - 系统配置：记忆图谱、存储、全局控制
- `/admin/agents` 列表 + `/admin/agents/:id/chat` 三栏对话；没有 Agent 详情路由，
  配置只在列表弹窗中编辑；会话 ID 不写入 URL。
- `/admin/schedules` 复用用户端定时任务页面，通过 `isAdminRoute()` 自动切 admin API。
- 没有管理端审批中心；五类审批分散在各自页面。
- 没有管理端工作台；`/admin` 仪表盘只是只读 KPI + 快捷入口。

### 2.4 移动端

- 移动端是纯用户壳：`/m/chat`、`/m/approvals`、`/m/devices`、`/m/mine`，
  固定 4 个底部入口，读 `accountStore`，启动用户审批 WS。
- 管理员登录页表单本身手机可用，但登录后固定跳 `/admin`，进入固定 252px 侧栏的
  桌面 `AdminLayout`，手机上不可用。
- 移动端无 admin 路由、无 admin 登录跳转、无 admin 审批、无 admin 推送；
  用户端 `/work-items`、`/tool-confirmations` 与 admin token 强隔离（互相 403）。
- 若把 admin 页面放 `/m/admin`，现有 `isAdminPath` 只认 `/admin` 前缀，
  守卫/主题/401 跳转都会按用户端处理；放 `/admin/m` 改动最小。

### 2.5 关键断链（按优先级）

**P0 安全/正确性**

1. MCP 工具绕过 `granted_permissions` 与 `automation_policy`，使用全局静态凭证。
2. Agent 的 schedule_task list/delete 不按 `admin_agent_id` 过滤，可跨管理员操作。
3. 草稿 apply 绕过 `AdminAgentExecutionService`，不写审计、非原子、不校验预算；
   rollback 不写审计。
4. 无管理端审批/待办中心：草稿创建后无通知、无 WorkItem、无短信；只能按 Agent 轮询；
   同一管理员可自提自批。
5. 管理端定时任务挂 platform 账号：工作项/通知/推送/并发额度都在用户域，管理员不可见。

**P1 能力/产品**

6. 执行面只有 6 个动作，80 个可授权权限授予后无动作可执行。
7. 无 Agent run 记录（对话只有消息；invoke 只有审计）。
8. 无管理端 work item / notification / WS 房间 / 推送设备。
9. 无移动端 admin 壳、审批、对话、推送；admin token 7 天无 refresh。
10. 权限语义冲突：`agent_pool:*` 同时表示用户端 Agent 池与管理端 Agent 治理；
    默认 operator 没有 agent_pool，只有 super_admin/自建角色能开工。

## 3. 目标形态

### 3.1 一级板块「管理员工作台」

建议侧边栏新增一级分组 **工作台**，下辖页面（路由均以 `/admin/workspace` 为前缀）：

| 页面 | 路由 | 内容 |
|---|---|---|
| 总览 | `/admin/workspace` | Agent 在线/启用、待审批、失败任务、预算告警、近期运行、无人值守健康度 |
| 对话 | `/admin/workspace/chat/:agentId?` | 选择 Agent、SSE 对话、会话历史、待批准变更、机密记忆确认 |
| Agent | `/admin/workspace/agents` | Agent 列表、创建/编辑、权限下放、自动化策略、预算、启停 |
| 待处理 | `/admin/workspace/inbox` | 统一收件箱：Agent 提案、工具提案、工作流版本、变更草稿、记忆确认、失败任务 |
| 定时任务 | `/admin/workspace/schedules` | 复用现有定时任务页，按 Agent 过滤、运行记录、启停/立即执行 |
| 运行与审计 | `/admin/workspace/runs` | Agent 活动流、对话/执行 run、失败原因、审计筛选（agent_id/action 前缀） |
| 能力配置 | `/admin/workspace/capabilities` | 工具/MCP/CLI/Skills/知识库/模型入口（链到既有板块，不复制页面） |

旧入口策略：`/admin/agents`、`/admin/agent-proposals`、`/admin/schedules` 等保留
**重定向**到工作台对应页面，避免两套入口；具体页面只保留一份实现。

### 3.2 后端 BFF 与单一权威

新增 `AdminWorkspaceService` / 路由（只做聚合与分派，不复制业务逻辑）：

- `GET /admin/workspace/overview`
  - agents：总数/启用/最近活跃/预算告警
  - inbox：按类型计数（draft/proposal/workflow_version/memory_confirmation/failed_run）
  - runs：最近成功/失败/耗时/token
  - schedules：即将执行/连续失败
- `GET /admin/workspace/inbox`：统一待办列表（类型、标题、Agent、风险、时间、来源）
- `POST /admin/workspace/inbox/{type}/{id}/approve|reject`：按类型分派到既有服务
- `GET /admin/workspace/runs`：统一 run 流（对话/单动作/定时）
- 权限：入口 `agent_pool:read` 或新增 `admin_workspace:read`；每个 section 再按
  其底层权限过滤；写操作仍校验原始权限（`agent_pool:manage`、`schedule_task:*` 等）。

### 3.3 统一 run 与 inbox 数据模型

- 新增 `admin_agent_run`：
  `id、agent_id、admin_user_id、trigger(chat/invoke/schedule)、status、started_at、
  finished_at、duration_ms、tokens、conversation_id、schedule_run_id、error_code、
  error_message、summary`。
- 新增 `admin_work_item`（或 `admin_inbox_item`）：
  `id、admin_user_id、agent_id、type、status、risk、title、payload、source_type、
  source_id、created_at、resolved_at、resolved_by`。
  - 由草稿/提案/工作流版本/失败任务/记忆确认投影生成，避免各页面各查一套。
  - `approve/reject` 写审计，支持 `resolved_by != created_by` 的职责分离（可配置）。
- `policy_change_draft` 增列 `agent_id`、`admin_user_id`、`risk`，建索引；从
  `impact.agent_id` 回填。
- 管理端定时任务不再使用 platform 账号承载工作项/通知：run 记录写
  `admin_agent_run` + `admin_work_item`，通知走 admin 房间。

### 3.4 扩展 Agent 执行面

按「读多写少、写必审批」扩展 `BOARD_ACTIONS`：

| 板块 | 先做（P1） | 后续（P2） |
|---|---|---|
| app | list / get / status | enable/disable（supervised） |
| workflow | list / runs | run / enable（supervised） |
| memory | stats / search / graph | decay（supervised） |
| audit | list / overview | — |
| tool/mcp/cli/skill | list / status | enable/disable（supervised） |
| user | list / get | disable（supervised + 二次确认） |
| model/model_provider | list / usage | 绑定变更（supervised） |
| schedule_task | list/create/delete（已有） | update/enable/run-now |

原则：

- 每个动作必须声明 `permission_code`、`kind(read/write/delete)`、`risk`、
  `automation_min_level`；`BoardToolExecutor` 是唯一执行入口。
- 危险动作默认 `supervised`，不得由 Agent 直接 autonomous。
- MCP 必须按 Agent 权限过滤；无法验证 principal 的 MCP server 在 admin agent 场景
  默认不装配。

### 3.5 无人值守闭环

- 定时任务/巡检失败 → 写 `admin_work_item` + admin 通知 + WS。
- 连续失败自动降级/停用；重试与恢复走统一 work item resume。
- 每日「Ops 巡检」Agent：检查失败任务、预算、存储、模型池、审批积压，产出
  「今日运维摘要」；只读动作 autonomous，修复动作 supervised。
- 审批：默认同管理员可自审，但可配置「必须他人审批」；所有决议写审计。

### 3.6 移动端管理员

推荐路由 **`/admin/m/*`**（不是 `/m/admin`），复用现有 `isAdminPath` 守卫、
admin token、主题、401 跳转与 nginx CIDR 保护。

- `/admin/m`：工作台总览（待审批、失败任务、Agent 状态）
- `/admin/m/inbox`：统一待办（审批/草稿/记忆确认/失败任务）
- `/admin/m/chat/:agentId?`：Agent 对话（复用 `ChatComposer` + `MarkdownContent`
  + `MemoryConfirmationCard`，适配 admin SSE 帧）
- `/admin/m/schedules`：定时任务列表/运行记录/启停
- `/admin/m/mine`：管理员信息、退出、主题
- 登录：复用 `/admin/login`，登录成功检测移动 UA → `/admin/m`。
- 实时：P1 先轮询 `/admin/workspace/overview` + `inbox` 计数；随后增加 admin WS
  房间 `admin:<id>` 与推送设备（`PushDevice` 增加 admin 归属或复用绑定账号）。
- 明确边界：admin token 不能调用用户端接口；「远程控制用户设备」仍需用户身份，
  移动端管理员只控制**管理端 Agent 与后台操作**。

## 4. 复用与新建清单

| 能力 | 复用 | 新建/改造 |
|---|---|---|
| Agent CRUD/权限/预算 | `AdminAgentService`、`AdminAgentExecutionService`、`AdminAgentBudgetGate` | 工作台页面、详情路由 |
| 对话 | `AdminAgentChatService`、`ssePost`、`ChatComposer`、`MarkdownContent` | 统一对话页（桌面 + 移动） |
| 审批 | `AdminChangeDraftService`、各提案服务 | `AdminWorkspaceService` inbox、`admin_work_item`、通知 |
| 定时任务 | `ScheduleTaskService`、`ScheduleExecutionService` | 去掉 platform 账号承载、admin run/work item |
| 审计 | `AuditLogService` | `agent_id`/`actor_type`/action 前缀筛选 |
| 记忆 | `AdminMemoryReadService`、`MemoryGraphService` | 工作台入口与 Agent 记忆深链 |
| 移动壳 | `MobileShell` 布局模式 | `MobileAdminShell`（独立导航/live hook） |
| 移动推送 | `PushGatewayService` 厂商通道 | admin 设备/房间 |
| 通知 | `ws_manager` | admin 房间与事件 |

## 5. 分阶段建议

### P0（先修安全与地基）

1. MCP 权限过滤；无法验证 principal 的 MCP 不装配。
2. schedule_task list/delete 按 Agent/管理员归属过滤。
3. 草稿 apply/rollback 走 `AdminAgentExecutionService`：审计、原子、预算。
4. `policy_change_draft` 增列 + 全局 pending 查询；`admin_work_item` 投影。
5. `admin_agent_run` 记录对话/invoke/schedule。
6. 工作台总览 + 待处理 BFF；旧入口重定向。

### P1（一站式与无人值守）

7. 工作台六个页面；Agent 详情路由；会话 ID 进 URL。
8. 扩展只读板块 + 安全写动作（supervised）。
9. 管理端通知/WS/推送；失败任务进 inbox。
10. 移动端 `/admin/m` 壳 + 总览/待办/对话/定时任务。

### P2（规模化）

11. 职责分离审批、审批 SLA、Ops 巡检 Agent、成本/预算告警。
12. 移动端原生推送、refresh token/设备绑定、生物识别二次确认。
13. 团队共享 Agent/归属转移、跨管理员协作。

## 6. 需要确认的产品决策

1. **工作台 IA**：一级分组下 6 个子页（推荐），还是单个大页面用 Tab？
2. **执行面优先级**：先做只读板块（app/workflow/memory/audit/tool），还是先补
   用户/订单等运营写操作？
3. **审批职责分离**：是否要求「创建者不能自审」？当前默认同一管理员可自提自批。
4. **移动端入口**：`/admin/m`（推荐，安全/守卫复用）还是 `/m/admin`（URL 更自然，
   但需要改全部守卫与主题判断）？
5. **无人值守默认策略**：写操作默认 supervised、只读 autonomous（推荐）；
   哪些写操作允许 autonomous？
6. **admin 与用户身份**：移动端管理员是否需要同时保留用户登录态，以远程控制用户设备？
   若不保留，移动端只控制 admin Agent 与后台。

## 7. 不做（本轮）

- 不做用户端审批的「管理员代批」：`tool_confirmation` 按用户账号隔离，admin token
  无法访问；需要跨 realm 授权模型，单独立项。
- 不把 CLI/MCP/API 工具全部塞进 Agent 执行面；先建权限/审批/审计地基，再逐板块开放。
- 不做原生推送 SDK 接入（P2）；P1 用前台 WS + 轮询。
