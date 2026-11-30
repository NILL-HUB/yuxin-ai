# admin_routes_1 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/admin_routes_1.py`
- 路由数：51
- 鉴权分布：admin(rbac) 51

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/agent-evolution` | admin(rbac) | query(limit:int) | unknown | 自进化概览：任务签名 → 已沉淀 App、样本量、进化次数与质量指标 |
| POST | `/admin/agent-evolution/run` | admin(rbac) | body(account_id:?) | unknown | 手动触发单账号的「重复任务 → App 提案/进化」扫描（每日巩固之外的补跑） |
| GET | `/admin/agent-proposals` | admin(rbac) | query(status:str, current_page:int, page_size:int) | unknown | — |
| POST | `/admin/agent-proposals` | admin(rbac) | body(requirement:?, draft_config:?, proposer_agent:?, capability_fingerprint:?, similar_agents:?) | {id, status} | — |
| POST | `/admin/agent-proposals/{proposal_id}/approve` | admin(rbac) | path(proposal_id:str!); body(comment:?) | unknown | — |
| POST | `/admin/agent-proposals/{proposal_id}/reject` | admin(rbac) | path(proposal_id:str!); body(comment:?) | unknown | — |
| GET | `/admin/apps` | admin(rbac) | query(current_page:int, page_size:int, search:?, status:?) | AdminAppPageResp | — |
| POST | `/admin/apps` | admin(rbac) | body(name:?, icon:str, description:str) | {id} | — |
| POST | `/admin/apps/batch/delete` | admin(rbac) | body(retention_days:?, app_ids:?) | BatchOperationResp | — |
| POST | `/admin/apps/batch/offline` | admin(rbac) | body(app_ids:?) | BatchOperationResp | — |
| POST | `/admin/apps/generate-icon-preview` | admin(rbac) | body(name:?, description:?) | {icon} | 生成应用图标预览（不落库）——admin 配置面专用（与 MCP 的预览端点同约定） |
| POST | `/admin/apps/import` | admin(rbac) | query(overwrite_name:str); body(json_data:?, overwrite_name:bool, format:?) | {id} | — |
| GET | `/admin/apps/tags` | admin(rbac) | — | {tags} | — |
| DELETE | `/admin/apps/{app_id}` | admin(rbac) | path(app_id:str!); body(retention_days:?) | null | — |
| GET | `/admin/apps/{app_id}` | admin(rbac) | path(app_id:str!) | AdminAppResp | — |
| PATCH | `/admin/apps/{app_id}` | admin(rbac) | path(app_id:str!); body(status:?, is_public:?, agent_metadata:?) | AdminAppResp | — |
| GET | `/admin/apps/{app_id}/analysis` | admin(rbac) | path(app_id:str!) | unknown | — |
| POST | `/admin/apps/{app_id}/conversations` | admin(rbac) | path(app_id:str!); body(query:?, debug_account_id:?, conversation_id:?, image_urls:?, reasoning_effort:?) | SSE | — |
| POST | `/admin/apps/{app_id}/conversations/delete-debug-conversation` | admin(rbac) | path(app_id:str!) | null | — |
| GET | `/admin/apps/{app_id}/conversations/messages` | admin(rbac) | path(app_id:str!); query(current_page:int, page_size:int, created_at:int, conversation_id:?) | {list, paginator} | — |
| POST | `/admin/apps/{app_id}/conversations/tasks/{task_id}/stop` | admin(rbac) | path(app_id:str!, task_id:str!) | null | — |
| GET | `/admin/apps/{app_id}/conversations/{conversation_id}/queue` | admin(rbac) | path(app_id:str!, conversation_id:str!) | {active_frame_count, active_message_id, active_run_id, items, paused, running} | — |
| POST | `/admin/apps/{app_id}/conversations/{conversation_id}/queue` | admin(rbac) | path(app_id:str!, conversation_id:str!); body(query:?, debug_account_id:?, image_urls:?, reasoning_effort:?) | {item} | — |
| POST | `/admin/apps/{app_id}/conversations/{conversation_id}/queue/ack` | admin(rbac) | path(app_id:str!, conversation_id:str!); body(item_id:?, claim_token:?) | {acknowledged} | — |
| POST | `/admin/apps/{app_id}/conversations/{conversation_id}/queue/claim` | admin(rbac) | path(app_id:str!, conversation_id:str!) | unknown | — |
| POST | `/admin/apps/{app_id}/conversations/{conversation_id}/queue/pause` | admin(rbac) | path(app_id:str!, conversation_id:str!); body(paused:bool) | {paused} | — |
| POST | `/admin/apps/{app_id}/conversations/{conversation_id}/queue/release` | admin(rbac) | path(app_id:str!, conversation_id:str!); body(item_id:?, claim_token:?) | {released} | — |
| DELETE | `/admin/apps/{app_id}/conversations/{conversation_id}/queue/{item_id}` | admin(rbac) | path(app_id:str!, conversation_id:str!, item_id:str!) | {removed} | — |
| GET | `/admin/apps/{app_id}/draft-app-config` | admin(rbac) | path(app_id:str!) | unknown | — |
| POST | `/admin/apps/{app_id}/draft-app-config` | admin(rbac) | path(app_id:str!) | null | — |
| POST | `/admin/apps/{app_id}/evolve` | admin(rbac) | path(app_id:str!); body(patch:?, quality_gate:bool, actor_agent_id:?) | unknown | 免审批进化：更新平台 Agent 草稿并自动发布（质量门禁） |
| GET | `/admin/apps/{app_id}/export` | admin(rbac) | path(app_id:str!) | unknown | — |
| POST | `/admin/apps/{app_id}/offline` | admin(rbac) | path(app_id:str!) | null | — |
| POST | `/admin/apps/{app_id}/prompt-compare/chat` | admin(rbac) | path(app_id:str!); body(query:?, preset_prompt:?, model_config:?, history:?, lane_id:str) | SSE | — |
| POST | `/admin/apps/{app_id}/prompt-compare/tasks/{task_id}/stop` | admin(rbac) | path(app_id:str!, task_id:str!) | null | — |
| POST | `/admin/apps/{app_id}/publish` | admin(rbac) | path(app_id:str!); body(share_to_square:bool) | {app_config_id, id, is_public, status} | 发布应用草稿配置为运行时配置（唯一合法发布入口） |
| GET | `/admin/apps/{app_id}/published-config` | admin(rbac) | path(app_id:str!) | unknown | — |
| POST | `/admin/apps/{app_id}/published-config/regenerate-web-app-token` | admin(rbac) | path(app_id:str!) | {token} | — |
| POST | `/admin/apps/{app_id}/regenerate-icon` | admin(rbac) | path(app_id:str!) | {icon} | 重新生成应用图标（管理端入口） |
| POST | `/admin/apps/{app_id}/share-to-square` | admin(rbac) | path(app_id:str!); body(tags:?) | null | — |
| GET | `/admin/apps/{app_id}/summary` | admin(rbac) | path(app_id:str!) | {summary} | — |
| POST | `/admin/apps/{app_id}/summary` | admin(rbac) | path(app_id:str!); body(summary:?) | null | — |
| PUT | `/admin/apps/{app_id}/system-protection` | admin(rbac) | path(app_id:str!); body(enabled:?, reason:?) | unknown | 解除/恢复系统内置应用保护 |
| POST | `/admin/apps/{app_id}/unshare-from-square` | admin(rbac) | path(app_id:str!) | null | — |
| GET | `/admin/apps/{app_id}/versions` | admin(rbac) | path(app_id:str!) | {list} | — |
| GET | `/admin/apps/{app_id}/wechat-config` | admin(rbac) | path(app_id:str!) | GetWechatConfigResp | — |
| POST | `/admin/apps/{app_id}/wechat-config` | admin(rbac) | path(app_id:str!); body(wechat_app_id:str, wechat_app_secret:str, wechat_token:str) | null | — |
| POST | `/admin/apps/{app_id}/workflow/debug` | admin(rbac) | path(app_id:str!) | SSE | — |
| GET | `/admin/chat-runs/{run_id}` | admin(rbac) | path(run_id:str!) | unknown | — |
| POST | `/admin/chat-runs/{run_id}/stop` | admin(rbac) | path(run_id:str!) | {cancel_requested, run_id} | — |
| GET | `/admin/chat-runs/{run_id}/stream` | admin(rbac) | path(run_id:str!); query(after:int) | SSE | — |
