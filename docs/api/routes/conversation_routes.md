# conversation_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/conversation_routes.py`
- 路由数：25
- 鉴权分布：user 25

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| POST | `/conversations/batch-delete` | user | body(conversation_ids:?, retention_days:?) | unknown | 批量删除会话（软删除 + 回收站；只删除当前账号自己的会话） |
| GET | `/conversations/placements` | user | — | unknown | 移动端会话入口：按执行位置聚合「有会话的」位置（云端置顶） |
| GET | `/conversations/recent` | user | query(page:int, page_size:int, device_id:?) | unknown | async 最近会话列表：async session 直查，不占用工作线程 |
| GET | `/conversations/schedule-groups` | user | query(limit:?) | unknown | 定时任务会话**按任务聚合**：任务卡（名称/频率/执行次数）+ 按天分组的日期列表 |
| GET | `/conversations/schedule-groups/{task_id}/runs` | user | path(task_id:str!); query(limit:?, date:?) | unknown | 某定时任务的执行明细（可按业务时区日期过滤） |
| GET | `/conversations/search` | user | query(limit:?, query:?) | SearchConversationsResp | async 搜索会话及其消息内容 |
| POST | `/conversations/{conversation_id}/compact` | user | path(conversation_id:str!); body(instructions:?) | unknown | 手动压缩会话上下文：生成一条 manual 分段（摘要 + 事实台账） |
| GET | `/conversations/{conversation_id}/credits` | user | path(conversation_id:str!) | unknown | 会话算力消耗汇总：每条消息的消耗 + 会话累计（聊天卡片回显历史用） |
| POST | `/conversations/{conversation_id}/delete` | user | path(conversation_id:str!); body(retention_days:?, agent_id:?) | null | async 删除会话（软删除 + 进入回收站，可指定留存天数；agent 代删默认 7 天） |
| GET | `/conversations/{conversation_id}/execution-target` | user | path(conversation_id:str!) | unknown | 读取会话执行位置：cloud（NULL）或 device（指定设备） |
| PATCH | `/conversations/{conversation_id}/execution-target` | user | path(conversation_id:str!); body(device_id:?, scope:?) | unknown | 切换会话执行位置；只写绑定，在线状态由执行时解析器判定 |
| POST | `/conversations/{conversation_id}/is-pinned` | user | path(conversation_id:str!); body(is_pinned:?) | null | async 更新会话置顶状态 |
| GET | `/conversations/{conversation_id}/messages` | user | path(conversation_id:str!); query(current_page:int, page_size:int, created_at:int, last_id:?) | {list, paginator} | async 会话消息分页：async session 直查，不占用工作线程 |
| POST | `/conversations/{conversation_id}/messages/{message_id}/delete` | user | path(conversation_id:str!, message_id:str!) | null | async 删除会话消息 |
| POST | `/conversations/{conversation_id}/messages/{message_id}/feedback` | user | path(conversation_id:str!, message_id:str!); body(score:?, rating:?, reason:?, comment:?) | unknown | 记录用户对某条回答的点赞/点踩（原因可选） |
| GET | `/conversations/{conversation_id}/name` | user | path(conversation_id:str!) | {name} | async 获取会话名称 |
| POST | `/conversations/{conversation_id}/name` | user | path(conversation_id:str!); body(name:?) | null | async 更新会话名称 |
| GET | `/conversations/{conversation_id}/tasks` | user | path(conversation_id:str!) | unknown | 任务树：本轮/本会话派发的子任务（inline + detached） |
| GET | `/conversations/{conversation_id}/tasks/{task_session_id}` | user | path(conversation_id:str!, task_session_id:str!) | unknown | 任务详情：inline 返回父消息轨迹；detached 额外返回子会话消息 |
| POST | `/conversations/{conversation_id}/tasks/{task_session_id}/detach` | user | path(conversation_id:str!, task_session_id:str!) | unknown | 把长任务提升为子会话（幂等） |
| GET | `/conversations/{conversation_id}/variables` | user | path(conversation_id:str!) | {list} | async 获取会话变量列表 |
| POST | `/conversations/{conversation_id}/variables` | user | path(conversation_id:str!); schema=SetVariableReq; +dynamic | unknown | async 设置会话变量 |
| POST | `/conversations/{conversation_id}/variables/batch` | user | path(conversation_id:str!); schema=BatchSetVariablesReq; +dynamic | {list} | async 批量设置会话变量 |
| POST | `/conversations/{conversation_id}/variables/delete-all` | user | path(conversation_id:str!) | {count} | async 清空会话变量 |
| POST | `/conversations/{conversation_id}/variables/{name}/delete` | user | path(conversation_id:str!, name:str!) | null | async 删除会话变量 |
