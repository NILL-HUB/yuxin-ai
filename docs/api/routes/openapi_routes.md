# openapi_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/openapi_routes.py`
- 路由数：3
- 鉴权分布：public 2、admin(openapi:read) 1

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/openapi/contract` | admin(openapi:read) | — | unknown | 管理端全量 API 契约（「API 管理 → 接口契约」页使用） |
| GET | `/api-docs` | public | — | unknown | Swagger UI（开发环境，CDN 资源） |
| GET | `/openapi.json` | public | — | unknown | 开发环境全量 OpenAPI 契约（生产默认关闭） |
