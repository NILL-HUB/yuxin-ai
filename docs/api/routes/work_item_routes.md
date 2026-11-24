# work_item_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/work_item_routes.py`
- 路由数：5
- 鉴权分布：public 5

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/work-items` | public | query(page:?, state:?, page_size:?) | {items, page, page_size, total} | — |
| GET | `/work-items/needs-person/count` | public | — | {count} | — |
| GET | `/work-items/{work_item_id}` | public | path(work_item_id:str!) | unknown | — |
| POST | `/work-items/{work_item_id}/cancel` | public | path(work_item_id:str!); body(reason:?) | unknown | — |
| POST | `/work-items/{work_item_id}/resume` | public | path(work_item_id:str!) | unknown | — |
