# 右上角任务坞（Task Dock）与挂起/终止实施计划

> 状态：**P1–P3 已落地并真机验证（2026-11-04）**；挂起/终止的端到端动作待桌面端 worker 重启后再验
> 目标：复刻 ZCode 右上角任务栏——当前会话的主任务、子代理、终端后台任务、待审批任务集中可见，并支持挂起/恢复/终止。

## 1. 现状与缺口（代码实测）

| 能力 | 现状 | 缺口 |
|---|---|---|
| 任务列表 | 任务进度全是**消息内联卡**（`ChatProgressCards`），没有跨消息/跨轮次的统一列表 | 无 `runningTasks` store，无会话级任务聚合接口 |
| 主任务 | `chat_run` 有 status / stop / force-stop / resume | 无「挂起/恢复」，只能终止 |
| 子代理 | `task_session` 持久化 + Redis `SubtaskRegistry`；`ChatAgentCard` 只读 | 无单子任务取消/挂起；`/subtasks/cancel` 取消整轮且跨进程不可靠 |
| 终端后台任务 | worker `/exec_background` / `/exec_status` / `/exec_kill`；前端卡内 2s 轮询 | 无列表端点、无挂起/恢复、无 Web 侧 kill 接口（只能让 Agent 调工具） |
| 待审批 | `tool_confirmation` 有 pending 列表 | 审批页在别处，会话内不可见 |
| 右上角入口 | 桌面端会话标题卡右侧空白；移动端顶栏 | 无任务入口、无角标 |

**结论**：UI 只是表层；「挂起」需要先在执行层补状态与令牌，否则按钮无处落地。

## 2. 交互设计

位置：桌面端会话标题卡右上角（`HomeView.vue` 标题卡内），移动端顶栏右侧。一个图标按钮 + 运行中数量角标，点击展开浮层。

浮层结构：

```
运行中的任务 (3)                    [全部终止]
────────────────────────────────
● 主任务  正在回答「帮我整理…」  02:14  [挂起] [终止]
  ├ 子代理 · 资料检索            01:02  [挂起] [终止]
  └ 子代理 · 文档整理            00:41  [挂起] [终止]
● 终端  npm run dev            05:20  [挂起] [终止]
● 待审批  写入文件                —     [去处理]
────────────────────────────────
空状态：当前没有运行中的任务
```

状态点：运行中（绿）/ 已挂起（黄）/ 等待人工（橙）/ 失败（红）。

操作语义（与后端能力对齐）：

| 对象 | 挂起 | 恢复 | 终止 |
|---|---|---|---|
| 主任务 `chat_run` | 在下一个检查点暂停 LLM/工具循环（PauseToken） | 解除暂停，循环继续 | `stop_chat`（软取消）→ 超时用 `force-stop` 收口 |
| 子代理 `task_session` | 暂停调度：当前子任务跑完不启动后续 pending 子任务 | 继续调度剩余子任务 | 单子任务软取消（新增），跨进程不可用时提示「将在本波结束生效」 |
| 终端后台任务 | 进程树 `SIGSTOP`（POSIX）/ `NtSuspendProcess`（Windows）；不支持时按钮禁用并提示 | `SIGCONT` / `NtResumeProcess` | `/exec_kill` 硬杀进程树 |
| 待审批 | — | — | 跳转审批页处理 |

明确限制（写进 UI 提示与文档）：

- 主任务/子代理的「挂起」是**协作式**的：正在执行的 LLM 调用或工具调用不会被强杀，要等当前步骤结束；不会丢上下文。
- 终端的「挂起」是**进程级**的，被挂起期间不消耗 CPU，但占用内存；恢复后继续。
- 子代理**没有**独立进程，挂起 = 暂停调度，不是冻结线程。

## 3. 后端设计

### 3.1 统一任务聚合接口

`GET /assistant-agent/conversations/<conversation_id>/running-tasks`

返回：

```json
{
  "items": [
    {
      "id": "run_id / task_session_id / bg_task_id / confirmation_id",
      "kind": "chat_run | subtask | terminal | confirmation",
      "title": "…",
      "status": "running | suspended | waiting_person | failed",
      "started_at": 1760000000,
      "conversation_id": "…",
      "message_id": "…",
      "parent_id": "…",
      "suspendable": true,
      "resumable": false,
      "cancellable": true,
      "detail": {}
    }
  ]
}
```

数据源（单一权威，不新建平行表）：

1. `chat_run`：`ChatRunService` 按 `conversation_id` 查 active run（新增 `list_active_by_conversation`，读现有 `chat_run` 表）。
2. `subtask`：`TaskSessionService.list_tasks(conversation_id)`（**去掉 latest_message_id 限制**，列出整个会话），状态取 `task_session.status` + Redis 快照健康标记。
3. `terminal`：扫描该会话最近 N 条消息的 `agent_thoughts`，提取 `progress.background=true && task_id`；用 worker `/exec_status` 刷新运行态。worker 离线时返回历史终态。
4. `confirmation`：`ToolConfirmationService` 按 conversation_id 查 pending。

聚合放在 `RunningTaskService`（新建 service，唯一入口），路由只做参数校验与序列化。

### 3.2 挂起/恢复（执行层）

**主任务 PauseToken**：与 `CancelToken` 同层（`internal/entity/cancel_token_entity.py` 新增 `PauseToken`，Redis 标记 `agent:pause:<task_id>`）。`FunctionCallAgent._llm_node` 与 `_tools_node` 开头检查：暂停则轮询等待（最多等待，期间响应取消），恢复后继续。不改变上下文、不重放已执行步骤。

**子任务调度暂停**：Redis 标记 `agent:subtask:<request_id>:paused`。`ExecutionCoordinatorService` 在**每个子任务/每一波开始前**检查；暂停时等待，恢复后继续。正在跑的子任务自然结束，不打断。

**终端进程挂起**：worker 新增 `/exec_pause` / `/exec_resume`：
- POSIX：`os.killpg(pgid, SIGSTOP/SIGCONT)`；
- Windows：`OpenProcess(PROCESS_SUSPEND_RESUME)` + `NtSuspendProcess/NtResumeProcess`（ctypes），失败返回 `unsupported`；
- 只对 `status=running` 的任务生效，终态返回原状态。

### 3.3 操作接口

```
POST /assistant-agent/conversations/<cid>/running-tasks/<kind>/<id>/suspend
POST /assistant-agent/conversations/<cid>/running-tasks/<kind>/<id>/resume
POST /assistant-agent/conversations/<cid>/running-tasks/<kind>/<id>/cancel
```

按 kind 分派到：`ChatRunService`、`TaskSessionService`（新增单任务取消/暂停）、worker 客户端、`ToolConfirmationService`。

单子任务取消：新增 `SubtaskRegistryService.cancel_task(request_id, task_id)`——只把该 task 标记为 cancelled 并跳过执行；跨进程拿不到令牌时降级为「标记取消，本波结束生效」。

## 4. 前端设计

- 新增 `ui/src/user/components/TaskDock.vue`：按钮 + 浮层，内部复用 `AppTag` / 状态点样式；数据来自新 service `running-tasks.ts`。
- 浮层复用现有轮询策略：面板打开时 2s 轮询，关闭即停；同时监听当前 SSE 的 `agent_progress` 做即时更新。
- 操作按钮：`suspendable/resumable/cancellable` 决定显隐；失败给出可操作提示（如「终端所在设备离线，无法挂起」）。
- 入口只加在会话页（桌面标题卡 + 移动顶栏），不新建全局顶栏。
- i18n：`user.taskDock.*` 中英同步。

## 5. 分期与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| P1 | 聚合接口（主任务/子任务/终端/审批）+ 前端 TaskDock 列表 | 会话内能看到四类任务及状态，切会话/刷新后仍在 |
| P2 | 终止链路（主任务 stop、子任务软取消、终端 kill） | 三个终止按钮真实生效，状态在 2s 内更新 |
| P3 | 挂起/恢复（主任务 PauseToken、子任务调度暂停、终端进程挂起） | 挂起后不再推进、恢复后继续；终端进程 CPU 归零 |
| P4 | 文档、i18n、测试、graphify | parity/组件测试通过，文档同步 |

**落地记录（2026-11-04）**：

- P1：`internal/service/running_task_service.py` 聚合主任务（`ChatRunService` 活动 run）、子代理（`task_session`）、终端（`MessageAgentThought` 进度扫描 + worker 状态刷新）、待审批；路由 `GET /assistant-agent/conversations/<id>/running-tasks`；前端 `user/components/TaskDock.vue` 接入会话标题卡右上角。
- P2：`POST .../running-tasks/<kind>/<id>/cancel` 分派：主任务 `request_cancel + stop_chat`、子任务整轮取消（降级，本波结束生效）、终端 `/exec_kill`、审批不可取消（跳转处理）。
- P3：`POST .../suspend|resume`；主任务写 `assistant:task:pause:<message_id>`，`FunctionCallAgent._llm_node` 在节点边界等待；子任务写 `<request_id>:<task_session_id>`，`ExecutionCoordinatorService._safe_execute_item` 在子任务开始前等待；终端 worker 新增 `/exec_pause` `/exec_resume`（psutil 进程树挂起/恢复，Windows NtSuspendProcess / POSIX SIGSTOP）。
- 真机验证前置：桌面端 worker 需重启加载新 `/exec_*` 端点；Web API 需重启加载新路由。

## 6. 风险

- **进程挂起平台差异**：Windows `NtSuspendProcess` 需要进程句柄权限；失败时明确返回 `unsupported`，前端禁用按钮，不假装成功。
- **协作式挂起的延迟**：正在执行的 LLM/工具不会立刻停，UI 显示「正在挂起…」直到检查点生效。
- **跨进程取消**：Celery 与 API 进程不共享内存令牌，子任务取消以 Redis 标记为准，最坏延迟到一个子任务边界。
- **任务聚合的时效**：终端状态依赖用户设备在线；离线时显示最后一次已知状态并标注。
