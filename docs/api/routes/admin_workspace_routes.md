# admin_workspace_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/admin_workspace_routes.py`
- 路由数：6
- 鉴权分布：admin(admin_workspace:read) 6

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/workspace/inbox` | admin(admin_workspace:read) | query(limit:?, offset:?, type:?, status:?) | {items} | — |
| GET | `/admin/workspace/inbox/counts` | admin(admin_workspace:read) | — | {counts, total} | — |
| POST | `/admin/workspace/inbox/resolve` | admin(admin_workspace:read) | body(type:?, id:?, action:?, reason:?) | unknown | — |
| GET | `/admin/workspace/overview` | admin(admin_workspace:read) | — | unknown | — |
| GET | `/admin/workspace/runs` | admin(admin_workspace:read) | query(limit:?, offset:?, agent_id:?, trigger:?, status:?) | {items} | — |
| GET | `/admin/workspace/runs/{run_id}` | admin(admin_workspace:read) | path(run_id:str!) | {agent_id, conversation_id, duration_ms, error_code, error_message, finished_at, id, schedule_run_id, started_at, status, summary, tokens, trigger} | — |
