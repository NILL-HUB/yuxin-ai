# 对话排队升级：服务端自动派发 + 全入口 run 化 + 逐字流式接管

- 日期：2026-11-17
- 状态：阶段 1、阶段 2 已完成（2026-11-17）；阶段 3（多端收口/通知）待续
- 前置：`docs/archive/superpowers-plans/2026-11-17-chat-interrupt-queue.md`（运行中插话/打断/排队 P0 已落地）

## 1. 目标与已确认取舍

| 决策 | 结论 |
| --- | --- |
| 派发范围 | 所有登录用户的对话入口（小钰、我的应用、公开 Web App、管理端应用调试） |
| 公开应用预览 | **不接入**：匿名访客、无登录身份，无法跨设备/无人值守 |
| 在场体验 | 做到**逐字流式**（外部 run 接管），不只“状态 + 结束后可见” |
| 定时任务方案 | **否决**：单次任务强制新建 schedule 会话、执行不产生 run/SSE、执行后自动归档不可见，语义与成本都不合适 |

## 2. 总架构（三阶段）

```
阶段 1：run 基础设施通用化 + 小钰服务端派发 + 小钰逐字接管
阶段 2：我的应用 / Web App / 管理端调试 「run 化」（统一执行底座）
阶段 3：全入口外部 run 逐字接管收口 + 通知/边界
```

### 2.1 为什么必须 run 化

服务端要“无人值守执行下一条”，前提是执行能脱离 HTTP 请求存在：

- 小钰：已是 run 化（`ChatRunService` + Celery + Redis 帧日志 + `GET /runs/<id>/stream` 回放），可直接派发。
- 我的应用 / Web App / 管理端调试：目前是**同步 SSE 生成器**，请求断开即执行上下文消失，没有 run 状态/帧日志/重连。服务端无法为它们派发。
- 统一路径：把这三类入口的提交改为「创建 run → Celery 通用执行器 → 写帧 → SSE 订阅」，执行器内部按 `entry_kind` 分派到既有 service 生成器（`AppDebugService.debug_chat` / `WebAppService.web_app_chat`），**不重写业务逻辑**。

### 2.2 服务端派发（单一权威）

新增 `ChatRunDispatchService`：

- `dispatch(account_id, conversation_id, query, entry_kind, entry_payload, image_urls, device_id, reasoning_effort) -> run_id`
  - `ChatRunService.create`（带 `entry_kind`）→ `set_request` → `run_chat_entry.delay`；
  - 收敛现有两处平行派发：`BackgroundTaskWakeService._dispatch_run`、`WorkItemService._resume_chat_run` 改为调用它。
- `dispatch_next_from_queue(conversation_id) -> dict | None`
  1. 队列暂停 → 返回；
  2. 会话运行标记 `agent:conv-running:<cid>` 存在 → 返回（本 run 的 finally 已清除，正常不会命中）；
  3. `SET NX agent:conv-dispatch:<cid>`（30s 防重复触发）；
  4. **服务端内部 `RPOP`** 队首（不走客户端 claim），按 `entry_kind` 派发；
  5. 成功记录 `dispatched`（run_id）；失败 `LPUSH` 回队首 + 记录错误。

派发点：通用执行器（`run_chat_entry`）在 `_execute_chat_run` 返回后调用 `dispatch_next_from_queue`（此时 finally 已 unmark，无时序竞争）。

### 2.3 队列模型扩展

`ChatQueueItem` 增加：

- `entry_kind`：`assistant_agent` / `app_debug` / `web_app` / `admin_debug`
- `entry_payload`：`app_id` / `token` / `admin_mode` 等（入队时**由后端按请求来源补全**，前端不传）
- 派发后状态（status dict 或独立 key）：`run_id` / `dispatched_at` / `last_error`

队列快照 `GET .../queue` 增加：

- `active_run_id` / `active_message_id` / `frame_count`（用 `ChatRunService` 的会话索引或 `RunningTaskService` 查询）
- `items` 保留“等待中”项；“执行中”由 active_run 承载，不再重复展示。

### 2.4 前端逐字接管

新增：

- `sseGet`（`ui/src/shared/utils/request.ts`）：现有只有 `ssePost`，`/runs/<id>/stream` 是 GET。
- `useExternalRunStream`（`ui/src/shared/hooks/`）：
  - 发现：队列轮询已返回 `active_run_id`（或复用 `/running-tasks`）；
  - 接管：若该 run 不是本端发起且本端没有活跃流 → 按 `message_id` 定位/创建占位消息 → `GET /runs/<id>/stream?after=<frame_count>` 订阅增量；
  - 渲染：复用 `applyChatStreamEvent`，各入口通过 `onEvent` 回调处理自己的计费/确认卡/澄清卡；
  - 结束：reload 历史、清理占位；
  - 去重：**接管时 after=frame_count**（跳过已落库/已回放帧），避免答案与计费重复。
- `ChatRunService.append_frame` 增加 `frame_count`（INCR），status 暴露给前端。

### 2.5 立即发送语义（服务端派发模式下）

1. `stop(pause_queue=true)` → 等终态（现有 `waitForIdleOrTimeout` / force-stop）；
2. `resume()` 只清暂停标记，**不触发客户端认领**（`enableClientDispatch=false`）；
3. 发送新消息；
4. 新 run 结束时服务端再派发队列。
   - 竞态安全：旧 run 结束时 paused 仍为 true；resume 后新 run 尚未结束；新 run 结束才派发。
   - 兜底：新消息发送失败 → 重新 `pause()` 并提示，避免队列“悬空”。

## 3. 阶段 1：基础设施 + 小钰

| 任务 | 产物 |
| --- | --- |
| 1.1 `ChatRunService` 扩展 | `entry_kind`、`frame_count`、`dispatch_info`（无迁移，全 Redis） |
| 1.2 `ChatRunDispatchService` | 统一派发（复用 `_dispatch_run` 语义），现有两处调用收敛 |
| 1.3 队列派发 | `dispatch_next_from_queue` + `agent:conv-dispatch` 锁 + 失败回退 |
| 1.4 派发点 | `run_assistant_agent_chat` 返回后派发 |
| 1.5 队列接口 | snapshot 返回 `active_run_id/active_message_id/frame_count`；入队补 `entry_kind` |
| 1.6 前端 hook | `enableClientDispatch=false`（小钰）；队列条“等待中/执行中” |
| 1.7 逐字接管 | `sseGet` + `useExternalRunStream` + HomeView/MobileChat 接线 |
| 1.8 验证 | 单测 + 真实 Redis/Celery 闭环（排队 3 条，关页面后自动跑完） |

## 4. 阶段 2：我的应用 / Web App / 管理端调试 run 化

| 任务 | 产物 |
| --- | --- |
| 2.1 通用执行器 | `run_chat_entry` Celery 任务：按 `entry_kind` 调用 `AssistantAgentService.chat` / `AppDebugService.debug_chat` / `WebAppService.web_app_chat` 生成器，复用 `_execute_chat_run` 的帧写入/停控/stall |
| 2.2 提交路由 run 化 | `POST /my/apps/<id>/chat`、`POST /web-apps/<token>/chat`、`POST /admin/apps/<id>/conversations` 改为创建 run + `iter_frames` |
| 2.3 停止/状态/重连 | 统一 run stop/status/stream；旧 task_id 停止接口保留兼容 |
| 2.4 管理端订阅 | `/admin/chat-runs/<id>/status|stream`（admin token 不能访问用户端 run 接口） |
| 2.5 前端接线 | 各入口拿 run_id 走统一停止；队列 `entry_kind` 对应派发 |
| 2.6 验证 | 各入口排队 2 条 + 关页面自动执行 + 重连回放 |

## 4A. 阶段 2 落地结果（2026-11-17）

- 通用执行器 `internal/task/chat_run_tasks.py::run_external_chat`：按 `entry_kind` 调用
  `AppDebugService.debug_chat` / `debug_chat_for_admin` / `WebAppService.web_app_chat`，写帧/终态/停止/自动派发；
- 提交路由 run 化：`POST /my/apps/<id>/chat`、`POST /web-apps/<token>/chat`、`POST /admin/apps/<id>/conversations`；
- 管理端 run 订阅/停止：`GET /admin/chat-runs/<id>`、`GET /admin/chat-runs/<id>/stream`、`POST /admin/chat-runs/<id>/stop`；
- 会话运行标记收敛到 `internal/service/conversation_running.py`（assistant 与外部入口共用）；
- 前端三入口 `enableClientDispatch=false` + run_id 停止 + 外部逐字接管；
- 真实验证：app_debug / admin_debug 完整跑通（conversation/message/answer 正确）；web_app 帧写入/停止正常（该应用执行本身较慢）。

## 5. 阶段 3：全入口逐字接管收口

- 各入口接入 `useExternalRunStream`（消息定位、确认卡/计费回调）；
- 会话列表/任务坞显示“排队任务执行中”；
- 多端同时打开的去重（只由持有订阅的一端渲染，其他端轮询历史）；
- 文档与回归。

## 6. 已知风险

| 风险 | 处置 |
| --- | --- |
| 同会话并发 run | `agent:conv-running` + `agent:conv-dispatch` 双闸；派发前检查 |
| 重复派发 | `SET NX` 派发锁 + run 创建幂等键（`queue_item_id`） |
| 帧重放重复计费/答案 | 接管用 `after=frame_count` 增量订阅 |
| 非 run 化入口行为回归 | 阶段 2 保留旧停止接口；每入口独立测试与验收 |
| 无人值守遇工具确认 | 保持阻塞等待，不自动放行；超时沿用现有策略 |
| 管理端鉴权边界 | admin 专用 status/stream 路由，不放宽用户端接口 |
