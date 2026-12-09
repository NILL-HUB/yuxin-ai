# admin_agent_host_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/admin_agent_host_routes.py`
- 路由数：9
- 鉴权分布：admin(agent_host:manage) 7、admin(agent_host:read) 2

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/agent-hosts` | admin(agent_host:read) | — | unknown | — |
| POST | `/admin/agent-hosts` | admin(agent_host:manage) | — | unknown | — |
| POST | `/admin/agent-hosts/probe-all` | admin(agent_host:manage) | — | unknown | — |
| DELETE | `/admin/agent-hosts/{host_id}` | admin(agent_host:manage) | path(host_id:str!) | unknown | — |
| PATCH | `/admin/agent-hosts/{host_id}` | admin(agent_host:manage) | path(host_id:str!) | unknown | — |
| POST | `/admin/agent-hosts/{host_id}/probe` | admin(agent_host:manage) | path(host_id:str!) | unknown | — |
| GET | `/admin/agent-workspaces` | admin(agent_host:read) | query(current_page:int, page_size:int, status:?, keyword:?) | unknown | — |
| POST | `/admin/agent-workspaces/{workspace_id}/destroy` | admin(agent_host:manage) | path(workspace_id:str!); body(purge_volume:bool) | unknown | — |
| POST | `/admin/agent-workspaces/{workspace_id}/stop` | admin(agent_host:manage) | path(workspace_id:str!) | unknown | — |
