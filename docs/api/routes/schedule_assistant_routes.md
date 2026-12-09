# schedule_assistant_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/schedule_assistant_routes.py`
- 路由数：44
- 鉴权分布：user 44

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/assistant-agent/background-tasks/{task_id}` | user | path(task_id:str!) | unknown | 查询本机后台任务状态（前端轮询；完成后返回终态 + 输出预览） |
| GET | `/assistant-agent/capabilities` | user | — | {capabilities} | async 获取辅助 Agent 当前可用能力 |
| POST | `/assistant-agent/chat` | user | query(after:int); body(query:?) | SSE | 提交对话任务，并以 SSE 订阅 run 事件 |
| POST | `/assistant-agent/chat/background` | user | body(query:?) | {run_id, status} | 提交对话任务后立即返回 run_id（不占用 HTTP 连接，任务后台执行） |
| GET | `/assistant-agent/chat/runs/{run_id}` | user | path(run_id:str!) | unknown | 查询对话 run 的运行态（移动端轮询/重连用） |
| POST | `/assistant-agent/chat/runs/{run_id}/force-stop` | user | path(run_id:str!); body(pause_queue:bool) | {force_closed, run_id} | 强制收口一个卡住的 run（前端停止超时后的兜底） |
| POST | `/assistant-agent/chat/runs/{run_id}/resume` | user | path(run_id:str!) | SSE | 从断点续跑一个失败 run（仅当存在 pending checkpoint 时可用） |
| POST | `/assistant-agent/chat/runs/{run_id}/stop` | user | path(run_id:str!); body(pause_queue:bool) | {cancel_requested, run_id} | 显式取消一个 run（只有这里和旧 stop 接口会取消任务） |
| GET | `/assistant-agent/chat/runs/{run_id}/stream` | user | path(run_id:str!); query(after:int) | SSE | 重新订阅一个 run 的 SSE 事件（after 为已消费帧数） |
| POST | `/assistant-agent/chat/{task_id}/stop` | user | path(task_id:str!) | null | async 停止与辅助智能体的对话聊天 |
| GET | `/assistant-agent/conversations` | user | query(limit:int) | GetAssistantAgentConversationsResp | async 获取与辅助智能体的最近会话列表 |
| GET | `/assistant-agent/conversations/{conversation_id}/active-run` | user | path(conversation_id:str!) | {run} | 查询该会话当前进行中的 run（跨端/重新进入会话时恢复工作步骤） |
| GET | `/assistant-agent/conversations/{conversation_id}/queue` | user | path(conversation_id:str!) | {active_frame_count, active_message_id, active_queue_item_id, active_queue_query, active_run_id, items, paused, running} | 读取会话排队：items（FIFO）、paused、running、执行中的 run |
| POST | `/assistant-agent/conversations/{conversation_id}/queue` | user | path(conversation_id:str!); body(query:?, image_urls:?, audio_urls:?, video_urls:?, file_urls:?, reasoning_effort:?) | {item} | 追加一条排队消息（当前任务结束后由服务端自动发送） |
| POST | `/assistant-agent/conversations/{conversation_id}/queue/ack` | user | path(conversation_id:str!); body(item_id:?, claim_token:?) | {acknowledged} | 确认认领项已成功发起（从 processing 移除并释放 active 锁） |
| POST | `/assistant-agent/conversations/{conversation_id}/queue/claim` | user | path(conversation_id:str!) | unknown | 原子认领队首。多端同时触发时只有一端能拿到（active 锁） |
| POST | `/assistant-agent/conversations/{conversation_id}/queue/pause` | user | path(conversation_id:str!); body(paused:bool) | {paused} | 暂停 / 恢复队列（用户点「停止」时暂停，点「继续发送」时恢复） |
| POST | `/assistant-agent/conversations/{conversation_id}/queue/release` | user | path(conversation_id:str!); body(item_id:?, claim_token:?) | {released} | 发送失败时把认领项放回队首 |
| DELETE | `/assistant-agent/conversations/{conversation_id}/queue/{item_id}` | user | path(conversation_id:str!, item_id:str!) | {removed} | 删除一条排队消息（任意在线端均可操作） |
| GET | `/assistant-agent/conversations/{conversation_id}/running-tasks` | user | path(conversation_id:str!) | unknown | 会话内运行任务聚合：主任务 / 子代理 / 待审批（终端由前端合并进度） |
| POST | `/assistant-agent/conversations/{conversation_id}/running-tasks/{kind}/{task_id}/{action}` | user | path(conversation_id:str!, kind:str!, task_id:str!, action:str!) | {error, ok} | 挂起 / 恢复 / 终止一个运行任务（按 kind 分派到对应执行层） |
| POST | `/assistant-agent/delete-conversation` | user | — | null | async 清空与辅助智能体的聊天会话记录 |
| POST | `/assistant-agent/home-route` | user | body(query:?) | {candidates, confidence, conversation_id, decision, reason} | 主页会话路由（只读）：判断新消息是续接旧会话还是新话题 |
| POST | `/assistant-agent/introduction` | user | — | SSE | async 生成辅助 Agent 个性化欢迎介绍（SSE 流式） |
| GET | `/assistant-agent/messages` | user | query(current_page:int, page_size:int, created_at:int, conversation_id:?) | {list, paginator} | async 获取与辅助智能体的消息分页列表 |
| GET | `/assistant-agent/running-tasks` | user | — | unknown | 账号级运行任务汇总（桌面组件收起态状态栏 / 悬停列表） |
| GET | `/openapi/api-keys` | user | query(current_page:int, page_size:int) | {list, paginator} | async 获取当前账号的 API 密钥分页列表 |
| POST | `/openapi/api-keys` | user | body(name:?, description:str) | {api_key} | async 创建 API 密钥 |
| POST | `/openapi/api-keys/{api_key_id}` | user | path(api_key_id:str!); body(name:?, description:?) | null | async 更新 API 密钥信息 |
| POST | `/openapi/api-keys/{api_key_id}/delete` | user | path(api_key_id:str!) | null | async 删除 API 密钥 |
| POST | `/openapi/api-keys/{api_key_id}/is-active` | user | path(api_key_id:str!); body(is_active:bool) | null | async 更新 API 密钥激活状态 |
| POST | `/openapi/chat` | user | body(app_id:?, image_urls:?, audio_urls:?, video_urls:?, end_user_id:str, conversation_id:str, query:str) | SSE | async 开放 Chat 对话接口（SSE 流式） |
| GET | `/schedule-tasks` | user | query(page:int, page_size:int) | {items, total} | async 获取定时任务列表 |
| POST | `/schedule-tasks` | user | body(name:?, prompt:?, trigger_type:?, cron_expression:?, run_at:?, desktop_device_id:?, interval_config:?, app_id:?, task_type:?, input_params:?, description:?, cron_humanized:?) | unknown | async 创建定时任务 |
| POST | `/schedule-tasks/confirm` | user | body(run_at:?, desktop_device_id:?, name:?, prompt:?, trigger_type:?, cron_expression:?, fingerprint:?, interval_config:?, app_id:?, task_type:?, input_params:?, cron_humanized:?) | unknown | async 确认创建定时任务（智能建议场景） |
| POST | `/schedule-tasks/humanize` | user | body(cron_expression:?) | {cron_humanized} | async 将 cron 表达式翻译为人类可读描述 |
| POST | `/schedule-tasks/parse` | user | body(history:?, input:?) | unknown | async 解析定时任务需求 |
| POST | `/schedule-tasks/reject-suggestion` | user | body(fingerprint:?) | null | async 忽略定时任务建议 |
| DELETE | `/schedule-tasks/{task_id}` | user | path(task_id:str!); body(retention_days:?, agent_id:?) | null | async 删除定时任务（进入回收站，可指定留存天数；agent 代删默认 7 天） |
| GET | `/schedule-tasks/{task_id}` | user | path(task_id:str!) | unknown | async 获取定时任务详情 |
| PUT | `/schedule-tasks/{task_id}` | user | path(task_id:str!); body(name:?, prompt:?, cron_expression:?, description:?, enabled:?, cron_humanized:?, trigger_type:?, interval_config:?, run_at:?, app_id:?, task_type:?, input_params:?, desktop_device_id:?) | unknown | async 更新定时任务 |
| POST | `/schedule-tasks/{task_id}/enable` | user | path(task_id:str!); body(enabled:bool) | unknown | async 启用/停用定时任务 |
| POST | `/schedule-tasks/{task_id}/run-now` | user | path(task_id:str!) | unknown | async 立即执行定时任务 |
| GET | `/schedule-tasks/{task_id}/runs` | user | path(task_id:str!); query(page:int, page_size:int) | {items, total} | async 获取定时任务执行记录 |
