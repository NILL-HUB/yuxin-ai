# admin_routes_3 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/admin_routes_3.py`
- 路由数：29
- 鉴权分布：admin(rbac) 29

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/billing-center/accounts` | admin(rbac) | query(group:?, start:?, end:?) | unknown | — |
| GET | `/admin/billing-center/events` | admin(rbac) | query(current_page:int, page_size:int, group:?, source_type:?, account_id:?, start:?, end:?) | unknown | — |
| GET | `/admin/billing-center/resources` | admin(rbac) | query(group:?, start:?, end:?) | unknown | — |
| GET | `/admin/billing-center/summary` | admin(rbac) | query(start:?, end:?) | unknown | — |
| GET | `/admin/model-keys` | admin(rbac) | query(current_page:int, page_size:int, provider:str, status:str, resource_kind:str, exclude_resource_kind:str) | AdminModelKeyPageResp | — |
| POST | `/admin/model-keys` | admin(rbac) | — | AdminModelKeyResp | — |
| DELETE | `/admin/model-keys/{key_id}` | admin(rbac) | path(key_id:str!) | null | — |
| PATCH | `/admin/model-keys/{key_id}` | admin(rbac) | path(key_id:str!) | AdminModelKeyResp | — |
| POST | `/admin/model-keys/{key_id}/status` | admin(rbac) | path(key_id:str!); body(status:?) | AdminModelKeyResp | — |
| GET | `/admin/model-pool/pricing-resources` | admin(rbac) | query(group:?, kind:?, search:?, start:?, end:?) | unknown | — |
| POST | `/admin/model-pool/pricing-resources` | admin(rbac) | — | unknown | — |
| POST | `/admin/model-pools/pricing-suggest` | admin(rbac) | body(fields:?, official:?, margin_ratio:num) | {applied, suggestions, warnings} | — |
| GET | `/admin/model-providers` | admin(rbac) | query(current_page:int, page_size:int, search:str, status:str) | AdminModelProviderPageResp | — |
| POST | `/admin/model-providers` | admin(rbac) | body(name:?, label:?, default_base_url:?); +dynamic | AdminModelProviderResp | — |
| GET | `/admin/model-providers/options` | admin(rbac) | — | AdminModelProviderOptionsResp | — |
| DELETE | `/admin/model-providers/{provider_id}` | admin(rbac) | path(provider_id:str!) | null | — |
| GET | `/admin/model-providers/{provider_id}` | admin(rbac) | path(provider_id:str!) | AdminModelProviderResp | — |
| PATCH | `/admin/model-providers/{provider_id}` | admin(rbac) | path(provider_id:str!); +dynamic | AdminModelProviderResp | — |
| POST | `/admin/model-providers/{provider_id}/status` | admin(rbac) | path(provider_id:str!); body(status:?) | AdminModelProviderResp | — |
| GET | `/admin/model-tiers` | admin(rbac) | — | AdminModelTierListResp | — |
| POST | `/admin/model-tiers` | admin(rbac) | — | AdminModelTierResp | — |
| DELETE | `/admin/model-tiers/{tier_code}` | admin(rbac) | path(tier_code:str!) | null | — |
| PUT | `/admin/model-tiers/{tier_code}` | admin(rbac) | path(tier_code:str!) | AdminModelTierResp | — |
| GET | `/admin/models` | admin(rbac) | query(current_page:int, page_size:int, search:str, provider:str, tier:str, status:str, model_type:str, exclude_model_type:str) | AdminModelPageResp | — |
| POST | `/admin/models` | admin(rbac) | — | AdminModelResp | — |
| DELETE | `/admin/models/{model_id}` | admin(rbac) | path(model_id:str!) | null | — |
| GET | `/admin/models/{model_id}` | admin(rbac) | path(model_id:str!) | AdminModelResp | — |
| PATCH | `/admin/models/{model_id}` | admin(rbac) | path(model_id:str!) | AdminModelResp | — |
| POST | `/admin/models/{model_id}/status` | admin(rbac) | path(model_id:str!); body(status:?) | AdminModelResp | — |
