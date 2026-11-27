# admin_tool_market_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/admin_tool_market_routes.py`
- 路由数：17
- 鉴权分布：admin(rbac) 17

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/capability-gaps` | admin(rbac) | query(days:int, min_count:int, limit:int) | {list} | — |
| GET | `/admin/tool-catalog` | admin(rbac) | query(current_page:int, page_size:int, keyword:?, source:?, status:?, transport_kind:?, kind:?) | unknown | — |
| POST | `/admin/tool-catalog/modelscope/import` | admin(rbac) | body(items:?, auto_propose:?) | {imported, proposals} | 收录检索结果（人工勾选）：写入目录为 approved，可选立即发起获取提案 |
| POST | `/admin/tool-catalog/modelscope/search` | admin(rbac) | body(query:?, kind:?, page:?, page_size:?) | {kind, list} | 按关键词检索魔搭（MCP / Skills），只返回预览，不落库 |
| GET | `/admin/tool-catalog/stats` | admin(rbac) | — | unknown | — |
| POST | `/admin/tool-catalog/sync` | admin(rbac) | body(sources:?, max_pages:?) | unknown | — |
| POST | `/admin/tool-catalog/{catalog_id}/status` | admin(rbac) | path(catalog_id:str!); body(status:?) | unknown | — |
| GET | `/admin/tool-lifecycle/config` | admin(rbac) | — | unknown | 只读展示当前阈值与目录源开关；写入统一走 /admin/global-control-config |
| GET | `/admin/tool-lifecycle/records` | admin(rbac) | query(current_page:int, page_size:int, action:?, tool_id:?) | unknown | — |
| POST | `/admin/tool-lifecycle/sweep` | admin(rbac) | body(dry_run:?) | unknown | 手动触发一轮淘汰扫描；`dry_run` 为空时取 admin 配置的 sweep_dry_run |
| GET | `/admin/tool-proposals` | admin(rbac) | query(current_page:int, page_size:int, status:?, tier:?, keyword:?) | unknown | — |
| POST | `/admin/tool-proposals` | admin(rbac) | body(gap_descriptor:?, gap_key:?, auto_decide:bool) | unknown | — |
| GET | `/admin/tool-proposals/stats` | admin(rbac) | — | unknown | — |
| GET | `/admin/tool-proposals/{proposal_id}` | admin(rbac) | path(proposal_id:str!) | unknown | — |
| POST | `/admin/tool-proposals/{proposal_id}/approve` | admin(rbac) | path(proposal_id:str!) | unknown | — |
| POST | `/admin/tool-proposals/{proposal_id}/reject` | admin(rbac) | path(proposal_id:str!); body(reason:?) | unknown | — |
| POST | `/admin/tool-proposals/{proposal_id}/rollback` | admin(rbac) | path(proposal_id:str!); body(reason:?) | unknown | — |
