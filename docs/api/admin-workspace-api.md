# 管理员 Agent 工作台 API

日期：2026-11-06
状态：已落地
入口：`/admin/workspace/*`（BFF）、`/admin/m/*`（移动端页面，复用同一组 API）

## 1. 定位

工作台 BFF 只做**聚合与分派**，不复制业务逻辑：

- 聚合：总览、统一待办、运行记录；
- 分派：草稿/提案/工作流版本/失败运行的决议交回原服务；
- 权限：入口统一要求 `admin_workspace:read`，写操作在服务层按待办类型
  再校验底层权限（`agent_pool:manage` / `app:update` /
  `tool_governance:manage` / `workflow:update`）。

## 2. 端点

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/admin/workspace/overview` | `admin_workspace:read` | Agent 状态、待办计数、24h 运行、定时任务健康度、近期 run |
| GET | `/admin/workspace/inbox` | `admin_workspace:read` | 统一待办，query：`type`、`status`、`limit`、`offset` |
| GET | `/admin/workspace/inbox/counts` | `admin_workspace:read` | 按类型计数（左侧角标/移动端 badge 使用） |
| POST | `/admin/workspace/inbox/resolve` | `admin_workspace:read` + 类型权限 | body：`{type,id,action,reason}`；`action=approve/reject/dismiss` |
| GET | `/admin/workspace/runs` | `admin_workspace:read` | run 列表，query：`agent_id`、`trigger`、`status`、`limit`、`offset` |
| GET | `/admin/workspace/runs/<run_id>` | `admin_workspace:read` | run 详情 |

## 3. 待办类型与决议权限

| type | 来源 | approve | reject | dismiss |
|---|---|---|---|---|
| `agent_draft` | `policy_change_draft`（pending） | 执行板块动作并标记 applied | 驳回（rolled_back） | — |
| `failed_run` | `admin_agent_run`（failed） | 标记已处理 | 标记已处理 | 标记已处理 |
| `agent_proposal` | `agent_creation_proposal`（pending，实时） | `AgentCreationProposalService.approve` | `.reject` | — |
| `tool_proposal` | `tool_acquisition_proposal`（pending，实时） | `ToolAcquisitionService.approve` | `.reject` | — |
| `workflow_version` | `workflow_version.review_status=pending`（实时） | `WorkflowService.approve_workflow_version` | `.reject_workflow_version` | — |

权限：`agent_draft`/`failed_run` 需要 `agent_pool:manage`；`agent_proposal`
需要 `app:update`；`tool_proposal` 需要 `tool_governance:manage`；
`workflow_version` 需要 `workflow:update`。

> 全局提案/工作流版本是平台级审批，不按管理员复制数据；BFF 实时读取并
> 标记 `is_live=true`，避免 `admin_work_item` 的唯一约束把全局条目绑给
> 第一个看到它的管理员。

## 4. 运行记录

`admin_agent_run` 是统一 run 台账，三个入口写入：

- `trigger=chat`：`AdminAgentChatService.chat`（含 token / 耗时 / 失败原因）；
- `trigger=invoke`：`POST /admin/agents/<id>/invoke`（含草稿结果）；
- `trigger=schedule`：`ScheduleExecutionService` 的 admin agent 分支
  （`schedule_run_id` 关联原调度记录）。

状态：`running` / `success` / `failed` / `drafted`。`failed` 运行会在下一次
工作台读取时投影为 `admin_work_item(type=failed_run)`，供统一待办处理。

### 4.1 MCP 的管理端显式启用

管理端 Agent **默认不装配**全局 `ASSISTANT_MCP_BINDINGS`（防止静态凭证绕过
`granted_permissions`）。确需启用时，在对应 binding 上显式声明：

```json
{
  "name": "ops-mcp",
  "transport": "streamable_http",
  "url": "https://mcp.example.com",
  "enabled": true,
  "admin_agent_principal_verified": true,
  "admin_agent_required_permission": "builtin_tool:read"
}
```

`admin_agent_principal_verified=true` 表示该 MCP Server 会校验管理端
`_principal_token`；`admin_agent_required_permission` 必须是 Agent 生效权限中的
一项，否则该 binding 不装配。未声明这两个字段的 binding 对用户端仍按原逻辑
工作，对管理端 Agent 一律跳过。

## 5. 前端入口（仅移动端）

管理员工作台是**手机远程遥控**，不维护桌面工作台 UI：

- 唯一界面：`/admin/m/*`（总览、待办、Agent 权限、对话、任务、运行记录、我的），复用同一组 API 与 admin token；
- 登录：用户端 H5 登录页底部「管理员登录」→ `/admin/m/login`（独立 admin 控制台样式）；
  手机浏览器访问 `/admin/login` 也会自动转到 `/admin/m/login`；
- 旧桌面路径 `/admin/workspace/*` 统一重定向 `/admin/m/overview`；
  `/admin/agents` → `/admin/m/chat`，`/admin/agents/:id/chat` → `/admin/m/chat/:id`，
  `/admin/agent-proposals`、`/admin/tool-proposals` → `/admin/m/inbox`；
  `/admin/schedules` 已恢复为桌面端「资源编排 → 定时任务」管理板块（共享 `ListView.vue`，
  列表走 `/admin/schedule-tasks?scope=all` 统一管理用户任务与平台任务；
  移动端 `/admin/m/schedules` 复用同一 `scope=all` 列表）；
- 管理员壳与用户壳完全分离：顶部 `ADMIN REMOTE` 控制台条 + 底部 5 项管理员导航，
  用户端「我的」自动审批 live hook 不会在管理员壳启动。
