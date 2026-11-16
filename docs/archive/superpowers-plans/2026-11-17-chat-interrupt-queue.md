# 对话中途插话 / 打断 / 排队（实施计划）

- 日期：2026-11-17
- 状态：已完成（2026-11-17，已归档到 `docs/archive/superpowers-plans/`）
- 参考：ZCode/Codex 的 `InputQueueState`（`queued_user_messages` 不限长 FIFO、`maybe_send_next_queued_input` 在轮次结束后自动发下一条、`suppress_queue_autosend` 抑制自动发送）

## 1. 背景与目标

用户在与小钰（或应用 agent）对话时发现任务跑歪，当前前端在**同一会话有未结束轮次时直接拦截提交**（`home-stream-round.ts` 的 `shouldBlockSubmit` + 提示“上一轮未结束”），用户无法插话、打断或换目标。

本次交付：

1. **运行中可提交**：输入框保持可用，提交时弹出选择——**立即发送（打断当前任务）** 或 **排队等待**。
2. **排队不限长**：可连续排多条，当前任务正常结束后自动依次发送（FIFO）。
3. **队列存服务端（Redis）**：跨设备、跨入口可见可管理（手机可查看/删除电脑上排的队）。
4. **停止即暂停**：用户点“停止”后队列冻结并显示“已暂停 · 继续发送”，避免“点了停止任务又自己跑起来”。
5. **全入口统一**：小钰首页、移动端、我的应用对话、公开 Web App、管理端应用调试接入同一套服务端队列与 UI。

## 2. 核心语义

| 用户动作 | 行为 |
| --- | --- |
| 空闲时提交 | 直接发送（原逻辑） |
| 运行中提交 → 选“立即发送” | 停止当前 run（等待终态收口，超时 force-stop）→ 以新消息发起新一轮；**不暂停队列**；被打断任务已生成的内容保留为上下文 |
| 运行中提交 → 选“排队等待” | 消息入服务端队列，输入框清空，队列条显示该项 |
| 当前轮正常完成/失败 | 队列未暂停且无人认领 → 本端自动认领队首并发送 |
| 用户点“停止” | 取消当前 run + 队列置为暂停；队列条显示“已暂停 · 继续发送” |
| 用户点“继续发送” | 清除暂停并立即尝试认领队首 |
| 删除队列项 | 任意在线设备均可删除 |
| 刷新/换设备 | 从服务端拉取队列；若当前会话空闲且未暂停则自动继续消费 |

**队列驱动模型**：服务端只负责存储、暂停标记与原子认领；下一条由“打开着该会话的前端”认领后走各入口**现有**发送链路（因此流式渲染、计费、工具确认等行为完全复用，零重构）。

**明确边界**：所有端都关闭时队列停住（不会无人执行）；重新打开会话后自动继续。公开应用预览（`service_api`，匿名访客、`created_by=应用所有者`）不接入排队，仍保持只读预览语义。

## 3. 后端设计

### 3.1 Redis 结构（`api/internal/service/chat_queue_service.py`）

| key | 类型 | 说明 |
| --- | --- | --- |
| `agent:chat-queue:{conversation_id}` | list | 待发送队列（LPUSH 入队，RPOP 出队 → FIFO） |
| `agent:chat-queue-processing:{conversation_id}` | list | 已认领未确认项（claim 原子搬移） |
| `agent:chat-queue-paused:{conversation_id}` | string | `1` = 暂停 |
| `agent:chat-queue-active:{conversation_id}` | string | 认领后置位（TTL 10 分钟），防多端并发消费 |
| `agent:chat-queue-seq:{conversation_id}` | string | 序号（展示“第 N 条”） |

- 队列项 JSON：`{id, query, image_urls[], device_id, reasoning_effort, created_at, created_by}`
- 单会话安全上限 100 条（超出返回 409，防误刷；非产品配额）
- TTL 7 天；processing 项超过 60s 未 ack 自动回队首

### 3.2 服务方法

- `enqueue(conversation_id, account_id, payload)` / `list(conversation_id)` / `remove(conversation_id, item_id)` / `clear(...)`
- `set_paused(...)` / `is_paused(...)`
- `claim_next(conversation_id, account_id)`：Lua 原子检查暂停与 active，RPOPLPUSH 到 processing 并置 active
- `ack(conversation_id, item_id)`：删除 processing 项 + 清 active
- `release(conversation_id, item_id)`：processing 项放回队首 + 清 active
- `purge_stale_processing(conversation_id)`：超时 processing 回队首

### 3.3 路由（`api/app/http/schedule_assistant_routes.py`）

- `GET    /assistant-agent/conversations/<conversation_id>/queue` → `{items, paused, running, active_run_id}`
- `POST   /assistant-agent/conversations/<conversation_id>/queue` → 入队
- `DELETE /assistant-agent/conversations/<conversation_id>/queue/<item_id>` → 删除
- `POST   /assistant-agent/conversations/<conversation_id>/queue/pause` → `{paused}`
- `POST   /assistant-agent/conversations/<conversation_id>/queue/claim` → 认领（无则 204/空）
- `POST   /assistant-agent/conversations/<conversation_id>/queue/ack` / `release` → 确认/归还

归属校验（路由层统一）：`Conversation.created_by == account.id` 且 `invoke_from ∈ {assistant_agent, schedule, debugger, web_app}`、`is_deleted == False`。公开预览（`service_api`）不在允许集合，返回 403。

## 4. 前端设计

### 4.1 共享层

- `ui/src/shared/services/chat-queue.ts`：路由封装
- `ui/src/shared/hooks/use-chat-queue.ts`：队列状态、选择弹窗、轮询调度（会话页 3s，仅在有队列或运行中时）、`requestSubmit` / `maybeDispatch` / `pause` / `resume`
- `ui/src/shared/components/ChatQueueBar.vue`：队列条（序号、文本、暂停态、继续、删除）
- `ui/src/shared/components/ChatSubmitChoiceModal.vue`：运行中提交选择弹窗（默认高亮“排队等待”，打断需显式点击）
- `ChatComposer.vue`：新增队列条渲染与 `allowSubmitWhileStreaming` 下的“停止 + 发送”双按钮

### 4.2 接线清单

| 入口 | 发送函数 | 停止函数 | 会话 id |
| --- | --- | --- | --- |
| HomeView | `handleSubmit` | `handleStop` | `selectedConversationId` |
| MobileChat | `send` | `stop` | `conversationId` |
| MyAppChatPanel | `handleSubmit` | `handleStop` | `conversationId` |
| web-apps IndexView | `handleSubmit` | `handleStop` | `selectedConversation.id` |
| admin PreviewDebugChat | `handleSubmit` | `handleStop` | `selectedConversationId` |
| HomeView（公开预览） | 不接入（匿名） | — | — |

每个入口：运行中提交 → `requestSubmit`（弹选择）；轮次结束 → `maybeDispatch`；停止 → `pauseQueue`；挂载/切会话 → `refresh`。

## 5. 测试

- 后端：`api/test/internal/service/test_chat_queue_service.py`（入队/顺序/上限/暂停/原子 claim/多端竞争/超时回收/release）+ 路由归属校验测试
- 前端：`ui/src/shared/utils/__tests__/chat-queue.spec.ts`（纯状态机）、`ui/src/shared/hooks/__tests__/use-chat-queue.spec.ts`、`ui/src/shared/components/__tests__/ChatQueueBar.spec.ts`、`ChatSubmitChoiceModal.spec.ts`
- i18n：`npx vitest run src/i18n/__tests__/parity.spec.ts`

## 6. 文档同步

- `docs/prd/modules/01-agent-and-tool-pool.md`（对话执行与排队语义）
- `docs/prd/architecture-design.md`（Redis 队列 + 客户端消费架构）
- `docs/README.md`（如新增文档需登记）


## 7. 落地结果（2026-11-17）

- 后端：`ChatQueueService`（Redis list/zset + SET NX 认领锁 + 60s processing 回收）+ 用户侧 7 个路由 + 管理端 7 个路由（`/admin/apps/<app_id>/conversations/<id>/queue/*`）。
- 停止语义：`/assistant-agent/chat/runs/<run_id>/stop` 与 `force-stop` 支持 `pause_queue`（默认 true）。
- 前端：`useChatQueue`（单一权威）+ `ChatQueueBar` + `ChatSubmitChoiceModal` + `ChatComposer` 队列条与流式双按钮。
- 接入入口：小钰首页、移动端、我的应用对话、公开 Web App、管理端应用调试（公开应用预览因匿名 `service_api` 归属不接入）。
- 边界：服务端只存/认领不派发；所有端关闭时队列停住，重新打开会话后 4s 轮询自动继续。
- 验证：后端 `test_chat_queue_service.py` 11 项 + `test_chat_queue_routes.py` 3 项；前端 `use-chat-queue` 10 项、`ChatComposer` 8 项、`ChatSubmitChoiceModal` 3 项、i18n parity 通过；类型检查本次改动文件无错误。
