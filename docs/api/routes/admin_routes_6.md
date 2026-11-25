# admin_routes_6 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/admin_routes_6.py`
- 路由数：38
- 鉴权分布：admin(rbac) 37、public 1

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/admin-users` | admin(rbac) | query(current_page:int, page_size:int, search:?, status:?) | AdminUserPageResp | — |
| POST | `/admin/admin-users` | admin(rbac) | body(password:?, name:?, username:?, role_codes:?, email:?) | AdminUserResp | — |
| DELETE | `/admin/admin-users/{admin_id}` | admin(rbac) | path(admin_id:str!); body(reason:?) | AdminUserResp | 删除（注销）管理员账号 |
| GET | `/admin/admin-users/{admin_id}` | admin(rbac) | path(admin_id:str!) | AdminUserResp | — |
| PATCH | `/admin/admin-users/{admin_id}` | admin(rbac) | path(admin_id:str!); body(role_codes:?, name:?, email:?, status:?) | AdminUserResp | — |
| POST | `/admin/admin-users/{admin_id}/disable` | admin(rbac) | path(admin_id:str!) | null | — |
| POST | `/admin/admin-users/{admin_id}/enable` | admin(rbac) | path(admin_id:str!) | AdminUserResp | — |
| POST | `/admin/admin-users/{admin_id}/reset-password` | admin(rbac) | path(admin_id:str!); body(password:?) | AdminUserResp | — |
| POST | `/admin/admin-users/{admin_id}/sessions/revoke` | admin(rbac) | path(admin_id:str!) | RevokeAdminUserSessionsResp | — |
| POST | `/admin/auth/login` | public | body(password:?, identifier:?, email:?) | AdminPasswordLoginResp | — |
| POST | `/admin/auth/logout` | admin(rbac) | — | null | — |
| GET | `/admin/auth/me` | admin(rbac) | — | unknown | — |
| POST | `/admin/auth/password` | admin(rbac) | body(current_password:?, new_password:?) | unknown | — |
| POST | `/admin/auth/theme` | admin(rbac) | body(theme:?) | {theme} | 更新管理员主题（跨设备跟随，独立于用户账号主题） |
| GET | `/admin/routing-quality/feedback` | admin(rbac) | query(routing_log_id:?, source:?, page:int, page_size:int) | RoutingQualityFeedbackResp | — |
| POST | `/admin/routing-quality/feedback` | admin(rbac) | body(dimension_scores:?, comment:?, metadata:?, rating:?, routing_log_id:?) | RoutingQualityFeedbackResp | — |
| GET | `/admin/routing-quality/message-feedback` | admin(rbac) | query(rating:str, current_page:int, page_size:int) | unknown | — |
| GET | `/admin/routing-quality/metrics` | admin(rbac) | — | RoutingQualityMetricsResp | — |
| GET | `/admin/routing-quality/policy-changes` | admin(rbac) | query(status:str) | PolicyChangeListResp | — |
| POST | `/admin/routing-quality/policy-changes/{draft_id}/rollback` | admin(rbac) | path(draft_id:str!); body(reason:str) | unknown | — |
| GET | `/admin/routing-quality/suggestions` | admin(rbac) | query(status:str) | RoutingOptimizationSuggestionResp | — |
| POST | `/admin/routing-quality/suggestions/{suggestion_id}/accept` | admin(rbac) | path(suggestion_id:str!) | SuggestionActionResp | — |
| POST | `/admin/routing-quality/suggestions/{suggestion_id}/apply` | admin(rbac) | path(suggestion_id:str!) | unknown | — |
| POST | `/admin/routing-quality/suggestions/{suggestion_id}/dismiss` | admin(rbac) | path(suggestion_id:str!); body(reason:str) | SuggestionActionResp | — |
| GET | `/admin/routing-quality/suggestions/{suggestion_id}/preview` | admin(rbac) | path(suggestion_id:str!) | PolicyChangePreviewResp | — |
| GET | `/admin/routing-quality/task-episodes` | admin(rbac) | query(outcome:str, attribution:str, task_category:str, current_page:int, page_size:int) | unknown | — |
| GET | `/admin/routing-quality/task-episodes/distribution` | admin(rbac) | query(dimension:str) | unknown | — |
| GET | `/admin/routing-quality/task-episodes/overview` | admin(rbac) | — | unknown | — |
| GET | `/admin/routing-quality/task-episodes/trend` | admin(rbac) | query(bucket:str) | unknown | — |
| GET | `/admin/tool-governance` | admin(rbac) | query(current_page:int, page_size:int, source_type:?, risk_level:?, enabled:?, keyword:?) | AdminToolGovernancePolicyPageResp | — |
| POST | `/admin/tool-governance` | admin(rbac) | — | AdminToolGovernancePolicyResp | — |
| POST | `/admin/tool-governance/batch-risk` | admin(rbac) | body(policy_ids:?, risk_level:?) | AdminToolGovernanceBatchRiskResp | — |
| GET | `/admin/tool-governance/runtime-diagnostics` | admin(rbac) | — | unknown | — |
| GET | `/admin/tool-governance/stats` | admin(rbac) | — | AdminToolGovernanceStatsResp | — |
| DELETE | `/admin/tool-governance/{policy_id}` | admin(rbac) | path(policy_id:str!) | null | — |
| GET | `/admin/tool-governance/{policy_id}` | admin(rbac) | path(policy_id:str!) | AdminToolGovernancePolicyResp | — |
| PATCH | `/admin/tool-governance/{policy_id}` | admin(rbac) | path(policy_id:str!) | AdminToolGovernancePolicyResp | — |
| POST | `/admin/tool-governance/{policy_id}/status` | admin(rbac) | path(policy_id:str!); body(enabled:?) | AdminToolGovernancePolicyResp | — |
