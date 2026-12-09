# apps_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/apps_routes.py`
- 路由数：34
- 鉴权分布：user 34

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/apps` | user | query(current_page:int, page_size:int, search_word:?, published_only:bool) | {list, paginator} | async 获取应用分页列表 |
| POST | `/apps` | user | body(name:?, description:str, icon:str) | {id} | async 创建应用 |
| POST | `/apps/generate-icon-preview` | user | body(name:?, description:?) | {icon} | async 生成图标预览 |
| POST | `/apps/import` | user | query(overwrite_name:str); body(json_data:?, overwrite_name:bool, format:?) | {id} | async 导入应用 JSON |
| GET | `/apps/{app_id}` | user | path(app_id:str!) | GetAppResp | async 获取应用详情 |
| POST | `/apps/{app_id}` | user | path(app_id:str!); +dynamic | null | async 更新应用 |
| POST | `/apps/{app_id}/cancel-publish` | user | path(app_id:str!) | null | async 取消发布应用配置 |
| POST | `/apps/{app_id}/conversations` | user | path(app_id:str!); body(query:?, image_urls:?, audio_urls:?, video_urls:?, file_urls:?, conversation_id:str, reasoning_effort:str) | SSE | async 应用调试会话（SSE 流式） |
| POST | `/apps/{app_id}/conversations/delete-debug-conversation` | user | path(app_id:str!) | null | async 清空应用调试会话记录 |
| GET | `/apps/{app_id}/conversations/messages` | user | path(app_id:str!); query(current_page:int, page_size:int, created_at:int, conversation_id:?) | {list, paginator} | async 获取应用调试会话消息分页 |
| POST | `/apps/{app_id}/conversations/tasks/{task_id}/stop` | user | path(app_id:str!, task_id:str!) | null | async 停止应用调试会话 |
| POST | `/apps/{app_id}/copy` | user | path(app_id:str!) | {id} | async 拷贝应用 |
| POST | `/apps/{app_id}/delete` | user | path(app_id:str!); body(retention_days:?, agent_id:?) | null | async 删除应用（进入回收站，可指定留存天数；agent 代删默认 7 天） |
| GET | `/apps/{app_id}/draft-app-config` | user | path(app_id:str!) | unknown | async 获取应用草稿配置 |
| POST | `/apps/{app_id}/draft-app-config` | user | path(app_id:str!) | null | async 更新应用草稿配置 |
| GET | `/apps/{app_id}/export` | user | path(app_id:str!) | unknown | async 导出应用 JSON |
| POST | `/apps/{app_id}/fallback-history` | user | path(app_id:str!); query(app_config_version_id:?); body(app_config_version_id:?) | null | async 回退历史配置至草稿 |
| POST | `/apps/{app_id}/prompt-compare/chat` | user | path(app_id:str!); body(query:?, preset_prompt:?, model_config:?, history:?, lane_id:str) | SSE | async 提示词对比调试（SSE 流式） |
| POST | `/apps/{app_id}/prompt-compare/tasks/{task_id}/stop` | user | path(app_id:str!, task_id:str!) | null | async 停止提示词对比调试会话 |
| POST | `/apps/{app_id}/publish` | user | path(app_id:str!); query(share_to_square:str) | null | async 发布应用配置 |
| GET | `/apps/{app_id}/publish-histories` | user | path(app_id:str!); query(current_page:int, page_size:int) | {list, paginator} | async 获取应用发布历史分页 |
| GET | `/apps/{app_id}/published-config` | user | path(app_id:str!) | unknown | async 获取应用发布配置 |
| POST | `/apps/{app_id}/published-config/regenerate-web-app-token` | user | path(app_id:str!) | {token} | async 重新生成 WebApp 凭证 |
| POST | `/apps/{app_id}/regenerate-icon` | user | path(app_id:str!) | {icon} | async 重新生成应用图标 |
| GET | `/apps/{app_id}/summary` | user | path(app_id:str!) | {summary} | async 获取调试会话长期记忆 |
| POST | `/apps/{app_id}/summary` | user | path(app_id:str!); body(summary:?) | null | async 更新调试会话长期记忆 |
| GET | `/apps/{app_id}/versions` | user | path(app_id:str!) | {list} | async 获取应用版本对比数据 |
| GET | `/my/apps` | user | — | MyAppListResp | async 获取我的应用列表 |
| POST | `/my/apps/{app_id}/chat` | user | path(app_id:str!); body(query:?, conversation_id:?, image_urls:?, audio_urls:?, video_urls:?, file_urls:?, reasoning_effort:?) | SSE | async 我的应用会话（SSE 流式） |
| POST | `/my/apps/{app_id}/chat/{task_id}/stop` | user | path(app_id:str!, task_id:str!) | null | async 停止「我的应用」会话（与 /my/apps/<app_id>/chat 同一道使用权校验） |
| GET | `/web-apps/{token}` | user | path(token:str!) | unknown | async 根据 token 获取 WebApp 基础信息（需登录） |
| POST | `/web-apps/{token}/chat` | user | path(token:str!); body(query:?, conversation_id:?, image_urls:?, audio_urls:?, video_urls:?, file_urls:?, reasoning_effort:?) | SSE | async WebApp 对话（SSE 流式，需登录） |
| POST | `/web-apps/{token}/chat/{task_id}/stop` | user | path(token:str!, task_id:str!) | null | async 停止 WebApp 对话（需登录） |
| GET | `/web-apps/{token}/conversations` | user | path(token:str!); query(is_pinned:?, current_page:int, page_size:int) | GetConversationsResp | async 获取 WebApp 会话列表（需登录） |
