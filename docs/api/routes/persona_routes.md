# persona_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/persona_routes.py`
- 路由数：29
- 鉴权分布：user 19、admin(rbac) 10

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/persona-capabilities` | admin(rbac) | — | {list} | — |
| POST | `/admin/persona-capabilities` | admin(rbac) | — | unknown | — |
| DELETE | `/admin/persona-capabilities/{key}` | admin(rbac) | path(key:str!) | {deleted} | — |
| PATCH | `/admin/persona-capabilities/{key}` | admin(rbac) | path(key:str!) | unknown | — |
| GET | `/admin/personas` | admin(rbac) | query(search:?, status:?) | {list} | — |
| GET | `/admin/personas/config` | admin(rbac) | — | unknown | — |
| PATCH | `/admin/personas/config` | admin(rbac) | — | unknown | — |
| GET | `/admin/personas/{persona_id}` | admin(rbac) | path(persona_id:str!) | unknown | — |
| POST | `/admin/personas/{persona_id}/offline` | admin(rbac) | path(persona_id:str!) | unknown | — |
| POST | `/admin/personas/{persona_id}/review` | admin(rbac) | path(persona_id:str!) | unknown | — |
| GET | `/personas` | user | — | {list} | — |
| POST | `/personas` | user | — | unknown | — |
| GET | `/personas/capabilities` | user | — | {list} | — |
| GET | `/personas/config` | user | — | {auto_publish_safe, enabled, max_price_credits, min_price_credits, platform_fee_percent} | — |
| POST | `/personas/guide` | user | — | unknown | L1 对话式创作：把创作导师问答整理成分身草稿 |
| GET | `/personas/market` | user | query(limit:?, search:?) | {list} | — |
| GET | `/personas/skill-packages` | user | — | {list} | 创作者可绑定的 Skills（平台技能 + 自己的私有技能） |
| GET | `/personas/skills` | user | — | {list} | — |
| GET | `/personas/workflows` | user | — | {list} | — |
| GET | `/personas/{persona_id}` | user | path(persona_id:str!) | unknown | — |
| PATCH | `/personas/{persona_id}` | user | path(persona_id:str!) | unknown | — |
| POST | `/personas/{persona_id}/chat` | user | path(persona_id:str!) | unknown | — |
| POST | `/personas/{persona_id}/offline` | user | path(persona_id:str!) | unknown | — |
| POST | `/personas/{persona_id}/preview` | user | path(persona_id:str!) | unknown | — |
| POST | `/personas/{persona_id}/rating` | user | path(persona_id:str!) | unknown | — |
| GET | `/personas/{persona_id}/revenue` | user | path(persona_id:str!) | unknown | — |
| POST | `/personas/{persona_id}/rollback` | user | path(persona_id:str!) | unknown | — |
| POST | `/personas/{persona_id}/submit` | user | path(persona_id:str!) | {persona, submit} | — |
| GET | `/personas/{persona_id}/versions` | user | path(persona_id:str!) | {list} | — |
