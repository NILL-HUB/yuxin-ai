# user_routes_9 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/user_routes_9.py`
- 路由数：43
- 鉴权分布：user 27、public 12、admin(rbac) 4

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| POST | `/ai/chat` | admin(rbac) | body(question:?) | SSE | — |
| POST | `/ai/mcp-schema-chat` | admin(rbac) | body(question:?) | SSE | — |
| POST | `/ai/openapi-schema-chat` | admin(rbac) | body(question:?) | SSE | — |
| POST | `/ai/optimize-prompt` | admin(rbac) | body(prompt:?) | SSE | — |
| POST | `/ai/suggested-questions` | user | body(message_id:?) | unknown | — |
| POST | `/apps/{app_id}/share-to-square` | user | path(app_id:str!); body(tags:?) | null | — |
| POST | `/apps/{app_id}/unshare-from-square` | user | path(app_id:str!) | null | — |
| POST | `/audio/audio-to-text` | user | — | {text} | — |
| POST | `/audio/message-to-audio` | user | body(message_id:?) | SSE | — |
| POST | `/audio/text-to-audio` | user | body(sentence_stream:bool, text:?, message_id:?) | SSE | — |
| GET | `/membership/credit-transactions` | user | query(page:int, page_size:int) | CreditTransactionListResp | — |
| GET | `/membership/redeem-records` | user | — | RedeemRecordListResp | — |
| GET | `/membership/summary` | user | — | MembershipSummaryResp | — |
| GET | `/memory/confirmations/{confirmation_id}` | user | path(confirmation_id:str!) | unknown | 读取机密记忆确认详情（确认卡片用；主体键由 JWT 强制，越权一律 404） |
| POST | `/memory/confirmations/{confirmation_id}/cancel` | public | path(confirmation_id:str!) | unknown | 拒绝读取：不写入任何授权，记录置 cancelled |
| POST | `/memory/confirmations/{confirmation_id}/confirm` | public | path(confirmation_id:str!) | unknown | 允许读取：授权在 TTL 内生效，之后同一批机密记忆可直接注入对话 |
| POST | `/memory/consolidate/{user_id}` | user | path(user_id:str!); query(async_mode:str) | ConsolidationResp | — |
| GET | `/memory/digest/{user_id}` | user | path(user_id:str!); query(refresh:str) | MemoryDigestResp | — |
| GET | `/memory/graph/{user_id}` | user | path(user_id:str!) | GraphResp | — |
| GET | `/memory/graph/{user_id}/cluster/{cluster_type}` | user | path(user_id:str!, cluster_type:str!) | ClusterSubgraphResp | — |
| GET | `/memory/health` | public | — | {neo4j, pgvector, recall, recall_wait, redis, status, uptime_seconds, version, write, write_events} | — |
| POST | `/memory/retrieve` | user | body(view_names:?); schema=MemoryRetrieveReq; +dynamic | MemoryRetrieveResp | — |
| GET | `/memory/skills/{user_id}` | user | path(user_id:str!) | SkillListResp | — |
| GET | `/memory/timeline` | user | query(days:int, limit:int) | {days, periods, total} | 记忆时间线：按天聚合日记（用户侧「最近我做了什么」的回看入口） |
| POST | `/memory/write` | public | body(content:?, agent_id:?, memory_type:?) | MemoryWriteResp | — |
| GET | `/memory/{memory_id}` | user | path(memory_id:str!) | MemoryDetailResp | — |
| POST | `/memory/{memory_id}/decay` | user | path(memory_id:str!); body(decay_factor:?) | {memory_id, new_weight} | — |
| POST | `/memory/{memory_id}/edit` | user | path(memory_id:str!); body(new_content:?) | {error, new_memory_id, success} | — |
| POST | `/memory/{memory_id}/hard-delete` | user | path(memory_id:str!) | {deleted} | — |
| POST | `/memory/{memory_id}/soft-delete` | user | path(memory_id:str!); body(retention_days:?, agent_id:?) | {deleted} | — |
| GET | `/platform/{app_id}/wechat-config` | user | path(app_id:str!) | GetWechatConfigResp | — |
| POST | `/platform/{app_id}/wechat-config` | user | path(app_id:str!); body(wechat_app_id:str, wechat_app_secret:str, wechat_token:str) | null | — |
| GET | `/public/apps` | public | query(current_page:int, page_size:int, tags:str, search_word:str) | {list, paginator} | — |
| GET | `/public/apps/tags` | public | — | GetAppTagsResp | — |
| GET | `/public/apps/{app_id}` | public | path(app_id:str!) | unknown | — |
| GET | `/public/apps/{app_id}/a2a/conversations/{conversation_id}/messages` | public | path(app_id:str!, conversation_id:str!) | unknown | — |
| POST | `/public/apps/{app_id}/a2a/messages` | public | path(app_id:str!) | SSE | — |
| POST | `/public/apps/{app_id}/a2a/tasks/{task_id}/cancel` | public | path(app_id:str!, task_id:str!) | {cancelled} | — |
| POST | `/public/apps/{app_id}/fork` | user | path(app_id:str!) | ForkAppResp | — |
| POST | `/redeem-codes/redeem` | user | body(code:?) | RedeemCodeResp | — |
| GET | `/routing-logs/summary` | user | — | unknown | — |
| GET | `/wechat/{app_id}` | public | path(app_id:str!) | unknown | — |
| POST | `/wechat/{app_id}` | public | path(app_id:str!) | unknown | — |
