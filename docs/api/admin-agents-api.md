# 管理端 Agent API

管理端 Agent 治理的对外契约（设计见 [admin-agent-governance-design.md](../superpowers/specs/2026-09-15-admin-agent-governance-design.md)，机制见 [RBAC 权限模型 §9](../rbac.md)）。

- 路由实现：`api/app/http/admin_routes_7.py`
- 权限映射：`api/app/http/support.py` 的 `_admin_route_permission`（`/admin/agents*`：`GET → agent_pool:read`，`POST/PATCH/PUT/DELETE → agent_pool:manage`，未登记方法 fail closed）
- 统一响应包：`{"code": "success"|"validate_error"|"forbidden"|"not_found"|"unauthorized", "message": "...", "data": ...}`

> **鉴权前提**：所有端点都要求管理员 Bearer token；`GET` 走 `agent_pool:read`，写操作走 `agent_pool:manage`。**Agent 定义仅创建者可见/可改**——非属主返回 403，不存在返回 404。
>
> **实现约定（易踩坑）**：`admin["id"]` 由序列化层产出为**字符串**，而 `admin_agent.owner_admin_user_id` 是 **UUID 列**。路由层必须先 `UUID(str(admin["id"]))` 再交给服务，否则服务内 `get_agent` 的纯 Python 属主比较会恒不相等，合法属主也被误判 403。

---

## 1. 可下放权限（展示即受限）

### `GET /admin/agents/assignable-permissions`

权限：`agent_pool:read`

返回**当前管理员实际可下放**的权限点交集（`admin.permissions ∩ ASSIGNABLE_PERMISSIONS`），而非全量权限目录。管理员看不到自己没有的权限点，无从选择。

**响应 `data`**

```json
{
  "codes": ["model_pool:read", "builtin_tool:read"],
  "permissions": [
    { "code": "model_pool:read", "name": "查看模型池", "resource": "model_pool", "action": "read", "description": "查看模型池" },
    { "code": "builtin_tool:read", "name": "查看内置工具", "resource": "builtin_tool", "action": "read", "description": "查看内置工具" }
  ]
}
```

- `codes`：纯权限码列表（保持既有契约，供只取码的调用方使用）。
- `permissions`：与 `codes` **同源同序**的语义化明细，名称/资源/动作直接取自 RBAC 权限目录 `internal/core/rbac.py` 的 `PERMISSION_CATALOG`（经 `PERMISSION_BY_CODE` 索引）。前端据此显示中文名并按 `resource` 分组，**无需另调全量 `/admin/permissions`**（那会绕过安全交集，把不可下放的权限点暴露到选择器）。与「角色权限」管理页展示的是同一份目录，不存在第二套名称映射。

> 包一层 `codes` 便于日后追加 `total` / 分组字段而不破坏契约。封禁项（身份与权限体系，如 `role:*` / `permission:read` / `admin_user:*`）与未登记 resource 一律不出现在结果中（fail closed，见 `ASSIGNABLE_RESOURCES`）。

---

## 2. 板块与动作清单

### `GET /admin/agents/boards`

权限：`agent_pool:read`

返回已登记的治理板块与动作明细，供前端渲染"这个 Agent 能做什么"。

**响应 `data`**

```json
{
  "boards": ["builtin_tool", "schedule_task"],
  "actions": [
    {
      "board": "builtin_tool",
      "action": "list",
      "kind": "read",
      "permission_code": "builtin_tool:read",
      "description": "..."
    }
  ]
}
```

数据源为板块动作注册表 `api/internal/core/admin_agent_boards.py` 的 `BOARD_ACTIONS`（**未登记即拒绝**，fail closed）。

---

## 3. Agent 定义 CRUD

Agent 响应体（`AgentResp`）字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | string(UUID) | Agent ID |
| `name` | string | 名称 |
| `description` | string | 描述 |
| `prompt_key` | string \| null | 绑定的提示词 key（`prompt_template.key`），为空时用内置默认 |
| `granted_permissions` | string[] | 显式下放给该 Agent 的权限子集 |
| `automation_policy` | object | 板块 → `supervised` / `autonomous` / `blocked` |
| `budget_config` | object | 预算档位：`{daily_executions?, monthly_executions?, daily_tokens?, monthly_tokens?, per_run_tokens?}`，空/缺省 = 不限制。前四者为日/月**周期**额度（入口一次性校验）；`per_run_tokens` 为**单次唤醒** token 硬顶（工具循环内逐轮校验，超顶即中断） |
| `enabled` | bool | 是否启用 |
| `created_at` / `updated_at` | int | 秒级时间戳 |

### `GET /admin/agents`

权限：`agent_pool:read` — 列出**当前管理员自己创建**的 Agent。

**响应 `data`**：`{ "items": [AgentResp, ...] }`

### `POST /admin/agents`

权限：`agent_pool:manage`

**请求体**

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `name` | 是 | 名称 |
| `description` | 否 | 描述，默认 `""` |
| `prompt_key` | 否 | 提示词 key |
| `granted_permissions` | 否 | 权限子集，默认 `[]` |
| `automation_policy` | 否 | 板块自动化级别，默认 `{}` |
| `budget_config` | 否 | 预算档位（见 §3），默认 `{}`（不限制）；接受 `daily_executions` / `monthly_executions` / `daily_tokens` / `monthly_tokens` / `per_run_tokens` 五个键，值为非负整数，空键不落库 |

**响应 `data`**：`AgentResp`

**错误**：`400 validate_error` —— 越界下放（管理员自己不具备 / 系统不允许下放的权限点，由 `assert_grantable` 拒绝）或非法自动化级别（由 `_validate_policy` 拒绝）。

### `PATCH /admin/agents/<agent_id>`

权限：`agent_pool:manage` — 未提供的字段保持原值。

**请求体**：以下字段均可选——`name` / `description` / `prompt_key` / `granted_permissions` / `automation_policy` / `budget_config` / `enabled`。

**响应 `data`**：`AgentResp`

**错误**：`403 forbidden`（非属主）、`404 not_found`（不存在）、`400 validate_error`（越界下放 / 非法自动化级别）。

### `DELETE /admin/agents/<agent_id>`

权限：`agent_pool:manage` — 仅创建者可删除。物理删除。

**响应**：`data` 为 `null`，`message` 为 `删除 Agent 成功`

**错误**：`403 forbidden`（非属主）、`404 not_found`（不存在）。

---

## 4. 执行板块动作

### `POST /admin/agents/<agent_id>/invoke`

权限：`agent_pool:manage`（执行入口代表"让 Agent 在后台动手"，不接受只读权限触发）

**请求体**

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `board` | 是 | 板块标识 |
| `action` | 是 | 动作标识 |
| `payload` | 否 | 动作入参，默认 `{}` |

**响应 `data`**

```json
{ "outcome": "executed", "result": { "...": "..." }, "draft_id": null }
```

`outcome` 取值：

| 值 | 含义 |
| --- | --- |
| `executed` | 已真实执行（只读动作，或 `autonomous` 档写动作） |
| `drafted` | **未执行**，已产出变更草稿等待人工批准（`supervised` 档） |

执行链路：校验 `effective_permissions` 含该 action 所需权限点且判 `blocked` 熔断 → 按 `automation_policy` 分流 → 调板块实现体 → 写审计（`actor_type=agent` + `agent_id` + `admin_user_id`）。

**错误**：`403 forbidden`（权限不足 / Agent 已停用 / 非属主；被拒动作以 `admin_agent.<board>.<action>.denied` 记审计）、`404 not_found`（Agent 不存在）、`400 validate_error`（`board` / `action` 未登记等）。

---

## 4A. 草稿应用与回滚

### `POST /admin/agents/<agent_id>/drafts/<draft_id>/apply`

权限：`agent_pool:manage`

应用一条 `pending` 草稿。**顺序固定：先 `apply_draft` 落台账（审计留痕），再执行板块动作**
（与 `AdminAgentExecutionService` 的「先记账再执行」一致）；执行时该板块按 **autonomous** 处理
（人工点「应用」即人工授权，不再二次转草稿）。

- 归属隔离：仅可应用 `impact.agent_id` 为本 Agent 的草稿；
- 工具引用支持 `tool_id` 或 `name(+provider)`（Agent 的草稿 payload 常只有名称）；
- 板块校验失败返回 `400`（可读原因），草稿已标记 `applied`，如需撤销走回滚。

**响应 `data`**：`{"draft": {…}, "result": {…板块动作返回…}}`

**错误**：`403 forbidden`（非属主草稿）、`404 not_found`（Agent/草稿不存在）、`400 validate_error`（非 pending / 缺 board+action / 板块入参非法）。

### `POST /admin/agents/<agent_id>/drafts/<draft_id>/rollback`

权限：`agent_pool:manage`

把 `applied` 草稿标记为 `rolled_back`（body 可带 `{"reason": "…"}`），供审计追溯。

---

## 5. 待应用变更草稿

### `GET /admin/agents/<agent_id>/drafts`

权限：`agent_pool:read`

列出该 Agent 产出的**待应用**变更草稿（按 `impact.agent_id` 做归属隔离），供后台「待批准变更」消费。

**响应 `data`**

```json
{
  "items": [
    {
      "id": "…",
      "policy_type": "builtin_tool",
      "target_id": "…",
      "before_config": {},
      "after_config": {},
      "diff": {},
      "impact": { "agent_id": "…" },
      "status": "pending",
      "created_at": 1789200000
    }
  ]
}
```

**错误**：`403 forbidden`（非属主）、`404 not_found`（Agent 不存在）。

> **未接入项（明确标注）**：草稿的 `apply` / `rollback`（`AdminChangeDraftService.apply_draft` / `rollback_draft`）已提供能力，但「待批准变更」前端页与对应路由属后续阶段，当前只有测试调用。

---

## 6. 对话与会话

### `POST /admin/agents/<agent_id>/chat`

权限：`agent_pool:manage`（发起对话 = 让 Agent 动起来，不接受只读权限触发）

**请求体**：`{"query": "看看内置工具现状", "conversation_id": "<可选，续聊时传 UUID>"}`

**响应**：`text/event-stream`，逐帧格式 `event: <name>\ndata:<json>\n\n`：

| `event` | `data` | 说明 |
| --- | --- | --- |
| `ping` | `{"run_id","status","synthetic":true}` | run 引导帧（合成帧不占 `after` 游标；客户端可忽略） |
| `message` | `{"conversation_id": "..."}` | 会话已建立/复用 |
| `tool` | `{"call": {"name","args","id"}, "result": "<JSON 字符串>"}` | 一次板块工具调用及结果 |
| `answer` | `{"answer": "..."}` | 最终答复 |
| `error` | `{"error": "..."}` | 可读错误 |
| `end` | `{}` | 流结束 |

链路：解析 `AdminAgentPrincipal`（三重交集实时重算）→ 取/建会话 → 系统提示词
（Agent 的 `prompt_key`，缺省 `admin_agent_board_agent`）→ 装配板块工具（每板块一个）
→ 工具循环（上限 6 轮）→ 落库 → SSE。写动作仍按 `automation_policy` 分流
（`supervised` 产待批准草稿）。

**run 化（2026-12-15）**：本端点提交时创建 `entry_kind=admin_agent` 的 run（`account_id=admin:<admin_user_id>`），
返回 run 帧流（首帧为带 `run_id` 的合成 `ping`）。执行在 Celery worker 内由
`AdminAgentChatService.chat` 完成；权限按管理员**当前**启用状态与角色实时重算（不信任提交时权限快照），
`cancel_check` 与 run 停止联动。断线可用：

- `GET /admin/chat-runs/<run_id>`（状态 / 排障，`admin:access`；`admin_agent` run 仅发起管理员可读，非属主 403）
- `GET /admin/chat-runs/<run_id>/stream?after=N`（按原始帧下标重放 SSE）
- `POST /admin/chat-runs/<run_id>/stop`（取消；`admin_agent` run 仅发起管理员可停，worker 侧取消收口）

**逐帧推送**：`tool` 帧在工具循环**进行中**即时产出（每完成一次工具调用即推一帧），
不等循环结束一次性补帧——循环最长 6 轮、单轮可能是分钟级，集中补帧会让前端在此期间
只见 keep-alive。落库顺序仍为 `user → tool → assistant`。

**工具失败不中断对话**：工具入参非法（`action` 缺失 / `payload` 非 dict 等，由
`args_schema` 在进入工具 `_run` 之前校验并抛 `ValidationError`）与业务拒绝（无权限 /
未登记动作 / 板块未实现）一样，都以**可读 JSON** 作为该次 `tool` 帧的 `result` 回给
模型（形如 `{"ok": false, "board": ..., "error": "入参不合法: ..."}`），模型可据实改正
后重试，不产生 error 帧、不中断整轮。

**失败语义（重要）**：HTTP 鉴权通过后，**运行期业务失败**（非属主 / Agent 已停用 / 提示词缺失 /
feature 未启用 / 会话不属于该 Agent（续聊传了别个 Agent 的 `conversation_id`）/
工具循环超轮次不收敛）仍以 **SSE 帧 `event: error`** 表达（服务层把可预期异常统一转为本链路
error 帧，避免 `support._sse_response` 兜底改写成另一套 payload 结构）。
**提交阶段基础设施失败**（run 创建/队列表失败、`send_task` 未返回 task_id）返回 HTTP
`503 service_unavailable`（`code=service_unavailable`），不建僵尸 run（run 创建后投递失败会收口 failed）。

唯一的 HTTP 层 `400 validate_error`：**请求体结构非法**——body 里**缺失 `query` key**
（或为 `null`，schema `required=True` 校验失败），或 `conversation_id` 不是合法 UUID。
两者都发生在体参数校验阶段，尚未进入服务层。

> **注意区分 `query` 的两种「空」**：缺 key → 400；`query` 为空字符串（或纯空白）是
> **合法请求**，走 200 + SSE，服务层在帧内以 `event: error`（内容「消息不能为空」）
> 收尾。原因：HTTP 400 只留给「请求体结构非法」，而「用户确实发了空消息」是业务结论，
> 与其余业务失败保持同一套帧解析逻辑。

### `GET /admin/agents/<agent_id>/conversations`

权限：`agent_pool:read` — 列出该 Agent 的会话（先经 `get_agent` 校验归属）。

**响应 `data`**：`{"items": [{"id","admin_agent_id","title","created_at","updated_at"}]}`

**错误**：`403 forbidden`（非属主 —— `AdminAgentService.get_agent` 抛 `PermissionError`）、
`404 not_found`（Agent 不存在 —— `get_agent` 对不存在**返回 `None` 而非抛错**，
路由显式判空后抛 `NotFoundException`）。

### `GET /admin/agents/conversations/<conversation_id>/messages`

权限：`agent_pool:read` — 列出会话内消息（先经 `get_conversation` 校验会话归属）。

**响应 `data`**：`{"items": [{"id","role","content","tool_calls","created_at"}]}`，
`role ∈ {user, assistant, tool}`；`tool` 角色消息的 `tool_calls` 承载
`{"call": {...}, "result": "..."}`。

**错误**：`403 forbidden`（非会话归属管理员）、`404 not_found`（会话不存在）。

> **多轮上下文说明**：续聊时服务按 LLM 协议还原历史——每个 `tool` 行还原为
> 「携 `tool_calls` 的 assistant 消息 + 对应 `tool` 结果」成对结构；assistant 行
> 只还原文本。若还原成孤立 `tool` 消息，OpenAI 兼容接口会以 4xx 拒收。

---

## 7. 预算闸门

### `GET /admin/agents/<agent_id>/budget/usage`

权限：`agent_pool:read` — 当前周期（自然日 / 自然月）的预算用量。

**响应 `data`**

```json
{
  "budget_config": { "daily_executions": 10, "daily_tokens": 100000 },
  "usage": { "daily_executions": 2, "daily_tokens": 3400 }
}
```

实现：`api/internal/core/admin_agent_budget.py` 的 `AdminAgentBudgetGate`。计数存 Redis
周期键 `budget:{agent_id}:{metric}:{YYYYMMDD|YYYYMM}`（`incr` 累计），超限抛
`AdminAgentBudgetExceeded`（`invoke` 入口 HTTP 层转 `403`；`chat` 入口转 SSE `error` 帧并原样透出闸门文案）。
**Redis 不可用 → fail-open**（放行 + 记日志，不阻断既有行为）。超限**不写专属审计 action**（当前仅抛错 / 错误帧）。

**施加点（三入口）**：`POST /admin/agents/<id>/invoke`、`POST /admin/agents/<id>/chat`
（`AdminAgentChatService.chat` 入口）、admin 定时任务执行（`schedule_execution_service`
admin 分支）。`budget_config` 未配置（空 dict）→ 恒放行。

**单次唤醒 token 硬顶（`per_run_tokens`）**：语义不同于日/月周期额度——周期额度在
入口 `check_and_record` **一次性**校验，`per_run_tokens` 则在对话工具循环**内逐轮**
累计校验（`AdminAgentChatService._run_tool_loop` 每轮累计 `usage_state["tokens"]`
后比对），达到/超过即抛 `FailException`（"本次唤醒已达单次 token 上限（X/Y），已中断"）
并以 error 帧结束，避免空烧跑满轮次上限。未配置（缺省 0）= 不限制，行为与现状一致。
配套地，`chat` 构建 system prompt 时以 `per_run_tokens` 作为"本次唤醒剩余额度"注入
（提示词构建早于 `usage_state` 创建，故取全额额度而非实时累计值），引导 Agent 在
额度即将耗尽时主动安排下次唤醒。

---

## 8. 定时任务（admin_agent 通道）

管理端 Agent 的周期性自主执行：任务绑定 `admin_agent_id`（`ScheduleTask.admin_agent_id`，
`owner_type='admin'`），结果落 `schedule_task_run`，审计沿用 `actor_type=agent` 链路。
存在两条执行通道，由 `task_type` 区分：

- **`admin_agent_chat`（默认，L2 对话链）**：`create_task` 在仅绑定 `admin_agent_id`
  且未显式 `admin_agent_chat=False` 时生成的默认类型。执行时走
  `AdminAgentChatService.chat`（带记忆召回/写入、板块工具循环），失败一律以
  `event: error` 帧结束；`_run_admin_agent_chat` 解析到 error 帧即抛 `FailException`，
  `execute_task` 据此记 `success=False`（不会静默成成功空结果）。此通道忽略
  `input_params` 的 `board`/`action`。
- **`admin_agent_execution`（显式单动作）**：服务层由 `create_task(..., admin_agent_chat=False)` 显式指定，
  执行时按 `input_params` 的 `{board, action, payload}` 调
  `AdminAgentExecutionService.run`（自动按 `automation_policy` 分流）。**HTTP 入口现状**：
  `POST /admin/schedule-tasks` 不读取 `admin_agent_chat`，因此只要传了 `admin_agent_id`，
  `create_task` 会把 `task_type` 归一为 `admin_agent_chat`；`admin_agent_execution` 目前只由
  服务层调用（含存量任务）产生，没有对应的 HTTP 创建入口。

### 定时任务端点（统一入口）

`/admin/agents/<agent_id>/schedules` 系列端点**在代码中不存在**（全仓无该路由注册）。管理端 Agent 的定时任务统一走 `/admin/schedule-tasks`，以 `admin_agent_id` 绑定 Agent：

| 方法/路径 | 说明 |
| --- | --- |
| `GET /admin/schedule-tasks?page&page_size&agent_id=&scope=` | 任务列表；`scope=admin`（默认）仅平台级任务（`owner_type='admin'`，管理端 Agent 通道沿用），`scope=user` 仅用户任务，`scope=all` 返回用户+平台任务（管理端桌面「定时任务」板块用）；可选 `enabled=true|false` 对所有归属做通用启停过滤；可选 `user_enabled_only=true` 表示「平台任务（`owner_type='admin'`）无论启停全部保留、用户任务只保留启用中」的组合过滤（与 `scope=all` 配合；管理端分 tab 后分别使用 `scope=admin` 与 `scope=user&user_enabled_only=true`）；可选 `user_keyword=` 按归属账号搜索用户任务（匹配 `user_no` 用户ID / `username` 用户名 / `name` 姓名 / `email` 邮箱 / 固定账号 ID 的 UUID 片段，最长 100 字符），带该参数时只返回匹配用户的用户任务、不混入平台任务；`agent_id` 过滤绑定该 Agent 的任务；返回 `{items, total}`，每项含 `owner_type` / `account_id` / `owner_name`（用户任务归属显示名，平台任务为空） |
| `POST /admin/schedule-tasks` | 创建任务。字段：`name`（必填）、`prompt`（必填）、`trigger_type`（`cron`/`interval`/`once`）、`cron_expression`、`interval_config`、`description`、`cron_humanized`、`admin_agent_id`、`app_id`、`task_type`、`input_params`、`run_at`；传 `admin_agent_id` 时同时写入 `admin_user_id`（当前操作者） |
| `PUT /admin/schedule-tasks/<uuid:task_id>` | 更新任务 |
| `DELETE /admin/schedule-tasks/<uuid:task_id>` | 删除任务 |
| `POST /admin/schedule-tasks/<uuid:task_id>/enable` | 启停（body `{enabled}`） |
| `POST /admin/schedule-tasks/<uuid:task_id>/run-now` | 立即执行一次 |
| `POST /admin/schedule-tasks/parse` / `confirm` / `reject-suggestion` / `humanize` | 自然语言解析、确认、拒绝建议、文案人性化 |

权限：创建/更新/删除均按管理端 RBAC 门禁（路由在 `api/app/http/admin_routes_5.py`）；绑定 Agent 时 `ScheduleTaskService._validate_admin_agent_binding` 额外校验 Agent 归属。单个任务端点（GET/PUT/DELETE/enable/run-now/runs）以 `owner_type='any'` 放行管理端跨归属操作（可查看/启停/删除用户归属任务）；更新任务时后续应用/上下文/Agent 绑定校验仍按任务真实归属（`ScheduleTask.owner_type`）执行，不能借管理员身份给用户任务绑定管理端 Agent。管理端桌面「资源编排 → 定时任务」页（`/admin/schedules`）复用共享 `ListView.vue` / `RunsView.vue`，按归属分两个 tab 不混展示：**管理员任务** tab 传 `scope=admin`（平台任务，管理员创建，无论启停都显示）；**用户任务** tab 传 `scope=user&user_enabled_only=true`（仅启用中的用户任务，避免暂停任务刷爆列表），并提供 `user_keyword` 搜索框按用户ID/用户名等查询用户任务。移动端 `/admin/m/schedules` 同 tab 划分与策略。

**错误**：`400 validate_error`（名称/需求为空、`trigger_type` 非法、cron 非法、Agent 绑定不合法）、`404 not_found`（任务/Agent 不存在）。

---

## 9. 记忆读 API 与 GDPR 删除

### `GET /admin/agents/<agent_id>/memory/stats`

权限：`agent_pool:read` — 该主体（`admin:<admin_user_id>:<agent_id>`）的记忆规模统计。

**响应 `data`**

```json
{ "total_nodes": 12, "episodes": 9, "diaries": 3, "skills": 3, "recent_memories": [{ "id", "content", "created_at" }] }
```

`total_nodes` 不含 `:Diary`（日记是活动流水，不算长期记忆规模）；`diaries` 单独统计。

实现：`api/internal/service/memory/admin_memory_read.py`。Neo4j 按归属属性
（`admin_user_id` + `agent_id`）计数 + 抽样最近 Episode；**只读 + fail-open**
（引擎不可用 / 异常一律返回空结构，管理页不 500）。

### `GET /admin/agents/<agent_id>/memory/list?page=1&page_size=20&type=episode`

权限：`agent_pool:read` — 分页返回该主体的记忆。

`type` 可选 `episode`（默认，长期记忆）/ `diary`（日记）/ `all`（两者）；
未知值回落 `episode`。

**响应 `data`**：`{ "items": [{ "id", "title", "content", "updated_at" }], "total": int }`
（`title` 取节点 `summary`）。

**写入（与用户端共用同一入口）**：admin 直接写入某 Agent 的记忆使用
`POST /memory/write`，带 **admin JWT** 与 `{"content": "...", "agent_id": "<agent_uuid>"}`；
路由按 JWT realm 解析主体为 `MemoryOwnerKey.for_admin(admin.id, agent_id=...)`，
权限要求 `agent_pool:manage`，且校验 Agent 归属。不传 `agent_id` 时写管理员级记忆
（读侧对应 `agent_id` 缺省的哨兵口径）。

### `POST /admin/memory/gdpr-delete`

权限：`agent_pool:manage` — 记忆 GDPR 级联删除（Neo4j + pgvector + Redis + 审计）。

**请求体**：`{ "subject_type": "user"|"admin"|"agent", "subject_id": "<uuid>", "agent_id": "<uuid, agent 主体必填>" }`
——路由**不接收裸 owner_key**，服务端构造 `MemoryOwnerKey` 后交
`MemoryGovernor.gdpr_delete`。

**响应 `data`**：`{ "owner_key": "admin:<admin_uuid>:<agent_uuid>", "stats": { "neo4j_nodes", "neo4j_edges", "pgvector_rows", "redis_keys" } }`

**错误**：`400 validate_error`（非法 `subject_type` / UUID）、`403 forbidden`（无权限）。

### 机密记忆读取确认（`memory_confirmation_required` 卡片，2026-10-05）

对话流命中机密记忆（身份证 / 手机号 / 银行卡 / 密码 / 验证码 / 密钥）且未获授权时，
`POST /admin/agents/<agent_id>/chat` 的 SSE 流会先发一帧：

```
event: memory_confirmation_required
data:{"confirmation_id":"<hex>","memory_items":[{"memory_id","types","label","preview"}],"count":1}
```

`preview` 已脱敏（PII 替换为 `[PHONE_REDACTED]` 一类占位符）；与用户端事件同名、payload 同源
（`MemoryRecallOutcome.confirmation_payload()`，键为 `memory_items` 而非 `items`，避开用户端子任务契约）。

| 方法 + 路径 | 权限 | 说明 |
| --- | --- | --- |
| `GET /admin/agents/<agent_id>/memory/confirmations/<confirmation_id>` | `agent_pool:read` | 确认详情（状态 + 脱敏条目） |
| `POST .../confirm` | `agent_pool:manage` | 允许读取：写入 30 分钟有效的授权白名单（Redis），之后同一批记忆在 TTL 内可直接注入 |
| `POST .../cancel` | `agent_pool:manage` | 拒绝读取（不写任何授权） |

主体键与召回一致（`MemoryOwnerKey.for_admin(admin_user_id, agent_id)`）；跨 Agent / 跨管理员 /
过期 / 不存在一律 `404 not_found`（不泄露"存在但不属于你"）。Redis 不可用时：
读取按"未授权"、创建确认降级为「无卡片、保留文本提示」，绝不影响对话本身。
实现：`api/internal/service/memory/read_confirmation_service.py`（状态承载）+
`confidential_gate.py`（放行策略与确认创建）+ `AdminAgentChatService`（发帧）。

---

## 10. 尚未落地

| 能力 | 阶段 |
| --- | --- |
| MCP 动态身份注入 | P5 |
| 草稿 `apply` / `rollback` 的前端「待批准变更」页 | 后续阶段（服务能力已提供，见 §5） |
| admin 记忆深度可视化（图可视化 / 时间线） | P5（记忆面板 stats/list 已落地，见 §9） |
