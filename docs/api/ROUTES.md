# API 路由索引（自动生成）

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

## 总览

- 路由总数：828
- 唯一路径：710
- 鉴权分布：admin(rbac) 343、user 341、public 79、admin(system_config:manage) 17、admin(agent_pool:read) 10、admin(agent_pool:manage) 8、admin(agent_host:manage) 7、admin(admin_workspace:read) 6、admin(agent_host:read) 2、admin(order:view) 2、admin(payment_config:manage) 2、a2a 1、admin(tool_governance:read) 1、admin(openapi:read) 1、admin(orchestration_flag:read) 1、admin(orchestration_flag:update) 1、admin(order:manage) 1、admin(payment_config:read) 1、admin(refund:view) 1、admin(refund:manage) 1、admin(withdraw:view) 1、admin(withdraw:manage) 1
- SSE 路由：20
- 参数不完整（动态读取）：7
- 响应未知：29

## 模块

| 模块 | 路由数 | 鉴权分布 |
|---|---|---|
| [a2a_routes](routes/a2a_routes.md) | 2 | public 1、a2a 1 |
| [account_auth_routes](routes/account_auth_routes.md) | 54 | user 38、public 16 |
| [admin_agent_host_routes](routes/admin_agent_host_routes.md) | 9 | admin(agent_host:manage) 7、admin(agent_host:read) 2 |
| [admin_commerce_routes](routes/admin_commerce_routes.md) | 10 | admin(order:view) 2、admin(payment_config:manage) 2、admin(order:manage) 1、admin(payment_config:read) 1、admin(refund:view) 1、admin(refund:manage) 1、admin(withdraw:view) 1、admin(withdraw:manage) 1 |
| [admin_routes_1](routes/admin_routes_1.md) | 50 | admin(rbac) 50 |
| [admin_routes_2](routes/admin_routes_2.md) | 30 | admin(rbac) 30 |
| [admin_routes_3](routes/admin_routes_3.md) | 29 | admin(rbac) 29 |
| [admin_routes_4](routes/admin_routes_4.md) | 30 | admin(rbac) 30 |
| [admin_routes_5](routes/admin_routes_5.md) | 27 | admin(rbac) 27 |
| [admin_routes_6](routes/admin_routes_6.md) | 38 | admin(rbac) 37、public 1 |
| [admin_routes_7](routes/admin_routes_7.md) | 68 | admin(rbac) 50、admin(agent_pool:read) 10、admin(agent_pool:manage) 8 |
| [admin_routes_8](routes/admin_routes_8.md) | 79 | admin(rbac) 59、admin(system_config:manage) 17、admin(tool_governance:read) 1、admin(orchestration_flag:read) 1、admin(orchestration_flag:update) 1 |
| [admin_tool_market_routes](routes/admin_tool_market_routes.md) | 17 | admin(rbac) 17 |
| [admin_workspace_routes](routes/admin_workspace_routes.md) | 6 | admin(admin_workspace:read) 6 |
| [apps_routes](routes/apps_routes.md) | 34 | user 34 |
| [browser_session_routes](routes/browser_session_routes.md) | 5 | public 5 |
| [chat_routes](routes/chat_routes.md) | 2 | user 2 |
| [chunked_upload_routes](routes/chunked_upload_routes.md) | 6 | user 6 |
| [commerce_routes](routes/commerce_routes.md) | 24 | user 20、public 4 |
| [conversation_routes](routes/conversation_routes.md) | 25 | user 25 |
| [desktop_routes](routes/desktop_routes.md) | 9 | public 5、user 4 |
| [document_poster_routes](routes/document_poster_routes.md) | 3 | user 3 |
| [file_center_routes](routes/file_center_routes.md) | 11 | user 11 |
| [home_misc_routes](routes/home_misc_routes.md) | 41 | user 32、public 9 |
| [im_voice_routes](routes/im_voice_routes.md) | 5 | public 5 |
| [knowledge_mcp_routes](routes/knowledge_mcp_routes.md) | 51 | user 45、public 6 |
| [openapi_routes](routes/openapi_routes.md) | 3 | public 2、admin(openapi:read) 1 |
| [persona_routes](routes/persona_routes.md) | 29 | user 19、admin(rbac) 10 |
| [platform_session_routes](routes/platform_session_routes.md) | 6 | user 6 |
| [push_routes](routes/push_routes.md) | 2 | user 2 |
| [schedule_assistant_routes](routes/schedule_assistant_routes.md) | 44 | user 44 |
| [skills_tools_routes](routes/skills_tools_routes.md) | 12 | user 10、public 2 |
| [sms_callback_routes](routes/sms_callback_routes.md) | 1 | public 1 |
| [task_lifecycle_routes](routes/task_lifecycle_routes.md) | 2 | user 2 |
| [user_recycle_bin_routes](routes/user_recycle_bin_routes.md) | 6 | user 6 |
| [user_routes_9](routes/user_routes_9.md) | 43 | user 27、public 12、admin(rbac) 4 |
| [video_draft_routes](routes/video_draft_routes.md) | 5 | public 5 |
| [web_push_routes](routes/web_push_routes.md) | 5 | user 5 |
| [work_item_routes](routes/work_item_routes.md) | 5 | public 5 |
