# admin_routes_5 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/admin_routes_5.py`
- 路由数：27
- 鉴权分布：admin(rbac) 27

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/api-tools` | admin(rbac) | query(current_page:int, page_size:int, search_word:?) | {list, paginator} | — |
| POST | `/admin/api-tools` | admin(rbac) | body(openapi_schema:?, name:?, headers:?, task_keywords:?, icon:str) | null | — |
| POST | `/admin/api-tools/generate-icon-preview` | admin(rbac) | body(name:?, description:?) | {icon} | — |
| POST | `/admin/api-tools/import-file` | admin(rbac) | — | unknown | — |
| POST | `/admin/api-tools/import-url` | admin(rbac) | body(name:?, headers:?, overwrite:bool, task_keywords:?, url:?, description:?) | unknown | — |
| POST | `/admin/api-tools/validate-openapi-schema` | admin(rbac) | body(openapi_schema:?) | null | — |
| DELETE | `/admin/api-tools/{provider_id}` | admin(rbac) | path(provider_id:str!); body(retention_days:?) | null | — |
| GET | `/admin/api-tools/{provider_id}` | admin(rbac) | path(provider_id:str!) | GetApiToolProviderResp | — |
| PATCH | `/admin/api-tools/{provider_id}` | admin(rbac) | path(provider_id:str!); body(openapi_schema:?, name:?, headers:?, task_keywords:?, icon:str) | null | — |
| GET | `/admin/redeem-code-batches` | admin(rbac) | query(current_page:int, page_size:int, keyword:?) | RedeemCodeBatchPageResp | — |
| POST | `/admin/redeem-code-batches` | admin(rbac) | body(plan_id:?, quantity:?, expires_at:?, name:?, description:?) | GenerateRedeemCodesResp | — |
| POST | `/admin/redeem-code-batches/{batch_id}/disable` | admin(rbac) | path(batch_id:str!) | unknown | — |
| GET | `/admin/redeem-codes` | admin(rbac) | query(current_page:int, page_size:int, batch_id:?, status:?, code_keyword:?) | RedeemCodePageResp | — |
| POST | `/admin/redeem-codes/{code_id}/disable` | admin(rbac) | path(code_id:str!) | RedeemCodeResp | — |
| GET | `/admin/redeem-codes/{code_id}/plain` | admin(rbac) | path(code_id:str!) | PlainCodeResp | — |
| GET | `/admin/schedule-tasks` | admin(rbac) | query(enabled:?, user_enabled_only:?, page:int, page_size:int, agent_id:?, user_keyword:?, scope:?) | {items, total} | — |
| POST | `/admin/schedule-tasks` | admin(rbac) | body(interval_config:?, admin_agent_id:?, name:?, prompt:?, trigger_type:?, cron_expression:?, description:?, cron_humanized:?, run_at:?, app_id:?, task_type:?, input_params:?) | unknown | — |
| POST | `/admin/schedule-tasks/confirm` | admin(rbac) | body(name:?, prompt:?, trigger_type:?, cron_expression:?, cron_humanized:?, fingerprint:?, run_at:?, interval_config:?, app_id:?, task_type:?, input_params:?) | unknown | — |
| POST | `/admin/schedule-tasks/humanize` | admin(rbac) | body(cron_expression:?) | {cron_humanized} | — |
| POST | `/admin/schedule-tasks/parse` | admin(rbac) | body(history:?, input:?) | unknown | — |
| POST | `/admin/schedule-tasks/reject-suggestion` | admin(rbac) | body(fingerprint:?) | null | — |
| DELETE | `/admin/schedule-tasks/{task_id}` | admin(rbac) | path(task_id:str!); body(retention_days:?) | null | — |
| GET | `/admin/schedule-tasks/{task_id}` | admin(rbac) | path(task_id:str!) | unknown | — |
| PUT | `/admin/schedule-tasks/{task_id}` | admin(rbac) | path(task_id:str!); body(admin_agent_id:?, name:?, prompt:?, cron_expression:?, description:?, enabled:?, cron_humanized:?, trigger_type:?, interval_config:?, run_at:?, app_id:?, task_type:?, input_params:?) | unknown | — |
| POST | `/admin/schedule-tasks/{task_id}/enable` | admin(rbac) | path(task_id:str!); body(enabled:bool) | unknown | — |
| POST | `/admin/schedule-tasks/{task_id}/run-now` | admin(rbac) | path(task_id:str!) | unknown | — |
| GET | `/admin/schedule-tasks/{task_id}/runs` | admin(rbac) | path(task_id:str!); query(page:int, page_size:int) | {items, total} | — |
