# 管理员 Agent 自动化工作台：实施计划

日期：2026-11-06
状态：已落地（2026-11-06）
前置：`docs/research/2026-11-06-admin-agent-workspace-research.md`

## 1. 目标

把分散在资源编排/池治理/观测/系统配置里的管理端 Agent 自动化能力，收敛为一个
一级板块「工作台」，让管理员一站式完成：

- 选择/创建 Agent，分配权限、自动化策略与预算；
- 与 Agent 对话，让它执行后台运维动作；
- 审批 Agent 变更草稿、Agent/工具/工作流提案、机密记忆确认；
- 配置与查看定时任务，实现无人值守巡检；
- 查看 Agent 运行、失败、审计与预算；
- 移动端管理员登录后进入 `/admin/m`，远程审批与控制 Agent。

## 2. 信息架构（推荐）

侧边栏新增一级分组 **工作台**：

| 页面 | 路由 | 说明 |
|---|---|---|
| 总览 | `/admin/workspace` | Agent 状态、待处理、失败任务、预算告警、近期 run |
| 对话 | `/admin/workspace/chat/:agentId?` | Agent 选择、SSE、会话历史、草稿/记忆确认 |
| Agent | `/admin/workspace/agents` | 列表、详情、权限、自动化策略、预算、启停 |
| 待处理 | `/admin/workspace/inbox` | 统一收件箱（提案/草稿/工作流版本/记忆确认/失败任务） |
| 定时任务 | `/admin/workspace/schedules` | 复用现有任务页，按 Agent 过滤 |
| 运行与审计 | `/admin/workspace/runs` | 对话/invoke/定时 run、失败原因、审计 |
| 能力配置 | `/admin/workspace/capabilities` | 工具/MCP/CLI/Skills/知识库入口 |

旧路由保留重定向，不保留第二份页面：

```
/admin/agents              → /admin/workspace/agents
/admin/agents/:id/chat     → /admin/workspace/chat/:id
/admin/agent-proposals     → /admin/workspace/inbox?type=agent_proposal
/admin/tool-proposals      → /admin/workspace/inbox?type=tool_proposal
/admin/schedules           → /admin/workspace/schedules
/admin/observability/agent-evolution → /admin/workspace/runs?tab=evolution
```

## 3. 后端设计

### 3.1 AdminWorkspaceService（BFF）

文件：`api/internal/service/admin_workspace_service.py`
路由：`api/app/http/admin_workspace_routes.py`（或并入 admin_routes_7）

- `overview(admin_id)`：
  - agents：总数/启用/最近活跃/预算告警
  - inbox：按类型计数
  - runs：最近成功/失败/平均耗时/token
  - schedules：即将执行/连续失败/停用
- `inbox(admin_id, type?, status?)`：统一列表 + 计数；
  每项字段 `{id,type,title,summary,agent_id,risk,created_at,source_type,source_id}`。
- `resolve(admin_id, type, id, action, payload)`：按类型分派到既有服务，
  统一写审计；禁止在 BFF 内复制业务实现。
- `runs(admin_id, agent_id?, trigger?, status?)`：统一 run 流。

权限：

- 入口：`agent_pool:read`（复用）或新增 `admin_workspace:read`；
  **推荐新增** `admin_workspace:read`，避免把「用户端 Agent 池」权限语义混进来；
  默认授予 super_admin/operator/viewer。
- 每个 section 再按底层权限过滤；写操作仍校验 `agent_pool:manage` /
  `schedule_task:*` / `memory:manage` 等原始权限。

### 3.2 数据模型

1. `admin_agent_run`（新表）
   ```
   id, agent_id FK, admin_user_id FK, trigger(chat|invoke|schedule),
   status(running|success|failed|draft), started_at, finished_at,
   duration_ms, tokens, conversation_id, schedule_run_id,
   error_code, error_message, summary JSONB
   ```
2. `admin_work_item`（新表）
   ```
   id, admin_user_id, agent_id, type, status(pending|approved|rejected|expired),
   risk, title, summary, payload JSONB, source_type, source_id,
   created_at, resolved_at, resolved_by
   ```
   - 类型：`agent_draft`、`agent_proposal`、`tool_proposal`、
     `workflow_version`、`memory_confirmation`、`failed_run`。
3. `policy_change_draft` 增列：
   `agent_id UUID NULL`、`admin_user_id UUID NULL`、`risk VARCHAR(16)`；
   从 `impact->>'agent_id'` 回填；索引 `(status, agent_id)`。
4. `audit_log` 查询补 `agent_id`、`actor_type`、action 前缀过滤（无 schema 变更）。
5. 管理端定时任务：
   - 不再把 WorkItem/通知落在 platform 账号；run 写 `admin_agent_run`，
     异常/待处理写 `admin_work_item`；
   - `schedule_task.account_id` 仍可保留 platform 以兼容调度锁/并发，但
     **管理员可见性/通知不依赖它**；
   - 修复 `list/delete` 按 `admin_agent_id` + 管理员归属过滤。

### 3.3 执行面扩展

`BOARD_ACTIONS` 增加 `permission_code / kind / risk / automation_min_level` 元数据；
`BoardToolExecutor` 是唯一执行入口。

P1 板块（只读优先）：

| 板块 | 动作 |
|---|---|
| app | list / get / status |
| workflow | list / runs |
| memory | stats / search / graph |
| audit | list / overview |
| tool/mcp/cli/skill | list / status |
| model/model_provider | list / usage |

P2 安全写（supervised）：

- app enable/disable、workflow enable/run
- memory decay
- tool/mcp/cli/skill enable/disable
- user disable（需二次确认 + 职责分离可配）
- model binding 变更

硬性规则：

- 每个动作必须登记权限点；未登记 fail closed。
- MCP 按 `granted_permissions` 过滤；无法验证 principal 的 server 不装配。
- 写动作默认 `supervised`；`autonomous` 仅白名单只读/低风险动作。
- 所有执行写 `admin_agent_run` + `audit_log`；失败写 `admin_work_item`。

### 3.4 审批与通知

- 草稿 apply/rollback 统一走 `AdminAgentExecutionService`：审计、预算、原子状态。
- 创建草稿/提案/工作流版本/记忆确认 → 写 `admin_work_item` + admin 通知。
- `admin_work_item` 支持 `resolved_by` 与「创建者不可自审」开关（全局配置）。
- 管理端 WS：新增 `admin:<admin_id>` 房间与 `admin_work_item` 事件；
  前端 `use-admin-live` 订阅，移动端复用。
- 推送：P1 先轮询 + 前台 WS；P2 `PushDevice` 增加 admin 归属或复用
  `admin_user.account_id` 的绑定账号，接入原生推送。

## 4. 前端设计

### 4.1 桌面

新增目录：`ui/src/admin/views/workspace/`

- `WorkspaceLayout.vue`：一级板块壳（页头 + 子导航），复用 `AppPageScroll`/`AppCard`。
- `OverviewView.vue`：状态卡 + 待处理列表 + 失败任务 + 近期 run + 预算告警。
- `ChatView.vue`：三栏（Agent 列表 / 对话 / 草稿+记忆确认）；会话 ID 进 URL；
  复用 `ChatComposer`、`MarkdownContent`、`MemoryConfirmationCard`。
- `AgentsView.vue`：迁移现有 ListView；新增 Agent 详情路由
  `/admin/workspace/agents/:id`（权限、自动化、预算、定时任务、记忆、运行）。
- `InboxView.vue`：统一收件箱，类型筛选 + 批量审批；操作调用 BFF resolve。
- `SchedulesView.vue`：复用 `user/views/space/schedules/*`，按 Agent 过滤。
- `RunsView.vue`：run 列表 + 详情 + 审计筛选。
- `CapabilitiesView.vue`：工具/MCP/CLI/Skills/知识库/模型入口卡片（链到既有页面）。

导航/路由/i18n：

- `router/index.ts` 新增 `/admin/workspace/*` + 旧路由 redirect。
- `AdminLayout.vue` 新增一级分组「工作台」，菜单按权限过滤；子页面 active 高亮改用
  稳定 key + 前缀匹配，避免现有子路由不高亮问题。
- i18n 新增 `admin/workspace.ts`（zh/en），`adminLayout.menu.workspace`；
  旧 `admin.agents` 文案逐步迁移，保留复用。

### 4.2 移动端

新增 `ui/src/mobile/admin/`：

- `MobileAdminShell.vue`：底部 4 项「总览 / 待办 / 对话 / 我的」；
  独立导航/onboarding key；读 `useAdminStore`；不启动用户审批 live hook。
- `MobileAdminOverview.vue`：待办数、失败任务、Agent 状态。
- `MobileAdminInbox.vue`：统一待办，支持 approve/reject/rollback。
- `MobileAdminChat.vue`：Agent 选择 + SSE 对话 + 草稿/记忆确认。
- `MobileAdminSchedules.vue`：任务列表/运行/启停。
- `MobileAdminMine.vue`：管理员信息、退出、主题。
- 路由：`/admin/m/*`（`meta.realm='admin'`），登录成功检测移动 UA 后跳 `/admin/m`。
- 复用 `shared/services/admin-auth.ts`、`shared/services/admin-agents.ts`、
  `ChatComposer`、`MarkdownContent`、`MemoryConfirmationCard`。
- 明确：admin token 不能调用用户端接口；移动管理员只控制 admin Agent 与其后台动作。

## 5. 迁移与兼容

- 新表/新列迁移：`admin_agent_run`、`admin_work_item`、`policy_change_draft`
  增列；revision id 全局唯一、单 head，先用 `graph_guard` 校验。
- 旧入口：路由 redirect，不保留第二份页面；旧链接可用。
- 旧 `policy_change_draft` 的 `impact.agent_id` 回填新列；不回填 history。
- 管理端 schedule 的 platform 账号不迁移历史；新 run 写 admin 维度。
- 不做用户端审批代批；不做跨 realm 兼容层。

## 6. 测试矩阵

- 权限：工作台入口/各 section/写动作；operator/viewer/super_admin；
  跨管理员 Agent/定时任务不可见。
- 执行：每个新增 board action 的 allow/deny/draft/autonomous；MCP 过滤。
- 审批：inbox 聚合、resolve 分派、审计、职责分离、非法类型 fail closed。
- 运行：chat/invoke/schedule 三类 run 状态、失败、token、耗时。
- 定时任务：失败 → admin work item/通知；管理员可见；连续失败停用。
- 移动：admin 登录跳转、守卫、token 隔离、inbox 操作、chat SSE、退出。
- 回归：现有 admin agent chat/invoke/drafts/schedules/memory 测试；i18n parity；
  AdminLayout 菜单权限测试。

## 7. 实施顺序

1. **P0 安全修补**：MCP 过滤、schedule 归属、draft apply 审计/原子。
2. **数据地基**：admin_agent_run、admin_work_item、draft 增列/回填、迁移守卫。
3. **BFF**：overview/inbox/runs + 权限；审计筛选。
4. **桌面工作台**：路由/导航/总览/inbox/Agent/chat/schedules/runs/capabilities。
5. **旧路由重定向 + 文档同步**。
6. **移动端 /admin/m**：壳/登录跳转/总览/inbox/chat/schedules/mine。
7. **通知/WS/推送**：admin 房间、事件、失败任务提醒。
8. **执行面扩展**：只读板块 → 安全写板块（逐板块提交与测试）。

## 8. 验收标准

- 管理员登录后在一个一级板块内完成：选 Agent → 授权 → 对话 → 审批草稿 →
  配置定时任务 → 查看运行/失败/审计，不需要跳 5 个分组。
- 无人值守任务失败能在工作台待处理中出现，并通知管理员；可恢复/重试。
- Agent 执行任何后台动作都有 run + 审计；supervised 写动作必须经审批。
- 超管与 operator 的可见/可操作范围符合权限；跨管理员数据不可见。
- 移动端管理员可登录、看总览/待办、审批、与 Agent 对话、管理定时任务。
- 所有旧入口重定向可用，无第二套页面；文档与导航同步。

## 9. 落地状态（2026-11-06）

- 已完成：P0 安全修复、`admin_agent_run`/`admin_work_item`/draft 增列迁移、工作台 BFF、移动端 `/admin/m`（总览/待办/Agent 权限/对话/任务/我的）、独立管理员登录页、只读板块 app/workflow/audit/memory。**2026-11-06 修订：管理员工作台定位为手机远程遥控，桌面工作台 UI 已移除，旧桌面路径统一重定向 `/admin/m`。**
- 未做（P2）：admin WS 实时房间、原生推送、职责分离「创建者不可自审」开关、ops 巡检 Agent、跨管理员共享 Agent。

## 10. 原始待确认项（已按推荐默认落地，保留供追溯）

见调研文档 §6（IA、执行面优先级、职责分离、移动端路由、无人值守默认策略、
是否保留用户身份做设备远程控制）。
