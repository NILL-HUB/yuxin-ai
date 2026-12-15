# admin_routes_7 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/admin_routes_7.py`
- 路由数：68
- 鉴权分布：admin(rbac) 50、admin(agent_pool:read) 10、admin(agent_pool:manage) 8

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/agents` | admin(agent_pool:read) | — | AdminAgentListResp | 列出当前管理员**自己创建**的管理端 Agent（设计 §2：仅创建者可用） |
| POST | `/admin/agents` | admin(agent_pool:manage) | schema=AdminAgentCreateReq | AdminAgentResp | 创建一个管理端 Agent，并把权限子集显式下放给它（设计 §4） |
| GET | `/admin/agents/assignable-permissions` | admin(agent_pool:read) | — | AdminAgentAssignablePermissionsResp | 返回当前管理员**可下放**的权限点（交集，不是全量目录） |
| GET | `/admin/agents/boards` | admin(agent_pool:read) | — | unknown | 列出已登记的治理板块与动作 |
| GET | `/admin/agents/conversations/{conversation_id}/messages` | admin(agent_pool:read) | path(conversation_id:str!) | AdminAgentChatMessageListResp | 列出某会话的消息（仅会话归属管理员可见） |
| DELETE | `/admin/agents/{agent_id}` | admin(agent_pool:manage) | path(agent_id:str!) | null | 删除管理端 Agent（仅创建者） |
| PATCH | `/admin/agents/{agent_id}` | admin(agent_pool:manage) | path(agent_id:str!); schema=AdminAgentUpdateReq | AdminAgentResp | 更新管理端 Agent；未提供的字段保持原值 |
| GET | `/admin/agents/{agent_id}/budget/usage` | admin(agent_pool:read) | path(agent_id:str!) | unknown | 查询某 Agent 当前周期的预算用量（执行次数 / token，ADMIN-P4 T2） |
| POST | `/admin/agents/{agent_id}/chat` | admin(agent_pool:manage) | path(agent_id:str!); schema=AdminAgentChatReq | SSE | 与某个管理端 Agent 对话（SSE 流式，run 化底座） |
| GET | `/admin/agents/{agent_id}/conversations` | admin(agent_pool:read) | path(agent_id:str!) | AdminAgentConversationListResp | 列出某 Agent 的会话（仅创建者可见） |
| GET | `/admin/agents/{agent_id}/drafts` | admin(agent_pool:read) | path(agent_id:str!) | AdminAgentDraftListResp | 列出某 Agent 产出的待应用变更草稿（供后台「待批准变更」消费） |
| POST | `/admin/agents/{agent_id}/drafts/{draft_id}/apply` | admin(agent_pool:manage) | path(agent_id:str!, draft_id:str!) | {draft, result} | 应用一条待批准变更草稿：**先记账、再执行板块动作** |
| POST | `/admin/agents/{agent_id}/drafts/{draft_id}/rollback` | admin(agent_pool:manage) | path(agent_id:str!, draft_id:str!); body(reason:?) | unknown | 回滚一条已应用的变更草稿（标记 rolled_back，供审计追溯） |
| POST | `/admin/agents/{agent_id}/invoke` | admin(agent_pool:manage) | path(agent_id:str!); schema=AdminAgentInvokeReq | unknown | 执行一个板块动作（管理端 Agent 治理，设计 §7.1 执行四步） |
| GET | `/admin/agents/{agent_id}/memory/confirmations/{confirmation_id}` | admin(agent_pool:read) | path(agent_id:str!, confirmation_id:str!) | unknown | 读取确认详情（机密记忆确认卡片用） |
| POST | `/admin/agents/{agent_id}/memory/confirmations/{confirmation_id}/cancel` | admin(rbac) | path(agent_id:str!, confirmation_id:str!) | unknown | 拒绝读取（不写入任何授权） |
| POST | `/admin/agents/{agent_id}/memory/confirmations/{confirmation_id}/confirm` | admin(rbac) | path(agent_id:str!, confirmation_id:str!) | unknown | 允许读取命中过机密记忆的条目（授权在 TTL 内生效，见确认服务） |
| GET | `/admin/agents/{agent_id}/memory/list` | admin(agent_pool:read) | path(agent_id:str!); query(page:?, page_size:?, type:?) | unknown | 分页列出管理端 Agent 的记忆节点（ADMIN-P4 T4） |
| GET | `/admin/agents/{agent_id}/memory/stats` | admin(agent_pool:read) | path(agent_id:str!) | unknown | 管理端 Agent 记忆规模统计 + 最近片段（ADMIN-P4 T4） |
| GET | `/admin/billing-config` | admin(rbac) | query(code:?) | BillingConfigResp | — |
| PUT | `/admin/billing-config` | admin(rbac) | body(code:?) | BillingConfigResp | — |
| GET | `/admin/billing-reconciliations` | admin(rbac) | query(alert:?, current_page:int, page_size:int) | {list, paginator} | — |
| GET | `/admin/billing-reconciliations/margin` | admin(rbac) | — | unknown | — |
| POST | `/admin/memory/gdpr-delete` | admin(agent_pool:manage) | body(agent_id:?, subject_id:?, subject_type:?) | {owner_key, stats} | 记忆 GDPR 级联删除：按主体清理 Neo4j + pgvector + Redis（ADMIN-P4） |
| GET | `/admin/memory/graph` | admin(rbac) | — | unknown | 记忆图谱聚类（owner_type=user\|agent\|self） |
| GET | `/admin/memory/graph/cluster/{cluster_type}` | admin(rbac) | path(cluster_type:str!) | unknown | 记忆图谱单簇子图 |
| GET | `/admin/memory/nodes/{memory_id}` | admin(rbac) | path(memory_id:str!) | {content, created_at, entity_type, has_confidential, importance, last_accessed_at, memory_id, memory_type, name, related, retention, summary, tier, weight} | 记忆节点详情（含关联节点；机密内容已打码） |
| POST | `/admin/memory/nodes/{memory_id}/decay` | admin(rbac) | path(memory_id:str!); body(decay_factor:?) | {new_weight, success} | 管理员手动降权（memory:manage） |
| GET | `/admin/permissions` | admin(rbac) | — | PermissionResp | — |
| GET | `/admin/plans` | admin(rbac) | query(current_page:int, page_size:int, keyword:?, status:?) | AdminPlanPageResp | — |
| POST | `/admin/plans` | admin(rbac) | — | AdminPlanResp | — |
| DELETE | `/admin/plans/{plan_id}` | admin(rbac) | path(plan_id:str!) | AdminPlanResp | — |
| GET | `/admin/plans/{plan_id}` | admin(rbac) | path(plan_id:str!) | AdminPlanResp | — |
| POST | `/admin/plans/{plan_id}` | admin(rbac) | path(plan_id:str!) | AdminPlanResp | — |
| POST | `/admin/plans/{plan_id}/status` | admin(rbac) | path(plan_id:str!); body(status:?) | AdminPlanResp | — |
| GET | `/admin/roles` | admin(rbac) | — | RoleResp | — |
| POST | `/admin/roles` | admin(rbac) | body(code:?, name:?, permission_codes:?, description:?) | RoleResp | — |
| DELETE | `/admin/roles/{role_code}` | admin(rbac) | path(role_code:str!) | null | — |
| GET | `/admin/roles/{role_code}` | admin(rbac) | path(role_code:str!) | RoleResp | — |
| PATCH | `/admin/roles/{role_code}` | admin(rbac) | path(role_code:str!); body(name:?, description:?, permission_codes:?) | RoleResp | — |
| POST | `/admin/sandbox/activate` | admin(rbac) | body(capability:?, backend:?) | {item} | — |
| GET | `/admin/sandbox/configs` | admin(rbac) | query(capability:?) | {items} | — |
| POST | `/admin/sandbox/configs/{capability}/{backend}` | admin(rbac) | path(capability:str!, backend:str!); body(configs:?, credentials:?) | {item} | — |
| GET | `/admin/sandbox/overview` | admin(rbac) | — | {items} | — |
| POST | `/admin/sandbox/probe` | admin(rbac) | body(capability:?) | unknown | — |
| POST | `/admin/storage/activate` | admin(rbac) | body(backend:?) | StorageConfigItemSchema | — |
| GET | `/admin/storage/configs` | admin(rbac) | — | StorageConfigListSchema | — |
| POST | `/admin/storage/configs/{backend}` | admin(rbac) | path(backend:str!); body(configs:?) | StorageConfigItemSchema | — |
| POST | `/admin/storage/files/delete` | admin(rbac) | body(file_ids:?, retention_days:?, force:bool) | unknown | — |
| GET | `/admin/storage/migration/files` | admin(rbac) | query(page:int, page_size:int, source_backend:?, search_word:?, extension:?) | StorageMigrationListSchema | — |
| POST | `/admin/storage/migration/run` | admin(rbac) | body(file_ids:?, delete_source:bool, source_backend:?, target_backend:?, search_word:?, extension:?) | StorageMigrationResultSchema | — |
| GET | `/admin/storage/overview` | admin(rbac) | — | StorageOverviewSchema | — |
| GET | `/admin/storage/usage` | admin(rbac) | — | unknown | — |
| GET | `/admin/sub-pool-definitions` | admin(rbac) | query(current_page:int, page_size:int, pool_type:?, enabled:?, keyword:?) | unknown | — |
| POST | `/admin/sub-pool-definitions` | admin(rbac) | — | unknown | — |
| DELETE | `/admin/sub-pool-definitions/{def_id}` | admin(rbac) | path(def_id:str!) | null | — |
| GET | `/admin/sub-pool-definitions/{def_id}` | admin(rbac) | path(def_id:str!) | unknown | — |
| PATCH | `/admin/sub-pool-definitions/{def_id}` | admin(rbac) | path(def_id:str!) | unknown | — |
| POST | `/admin/sub-pool-definitions/{def_id}/status` | admin(rbac) | path(def_id:str!); body(enabled:str) | unknown | — |
| GET | `/admin/users` | admin(rbac) | query(current_page:int, page_size:int, keyword:?, search:?, status:?) | AdminCustomerUserPageResp | — |
| POST | `/admin/users` | admin(rbac) | body(email:?, name:?, password:?, username:?, phone:?) | AdminCustomerUserResp | — |
| GET | `/admin/users/{account_id}` | admin(rbac) | path(account_id:str!) | AdminCustomerUserResp | — |
| PATCH | `/admin/users/{account_id}` | admin(rbac) | path(account_id:str!); body(name:?, email:?, phone:?, password:?) | AdminCustomerUserResp | — |
| POST | `/admin/users/{account_id}/credits/adjust` | admin(rbac) | path(account_id:str!); body(amount:?, reason:?, request_id:?) | unknown | 运营手动调整用户算力（补偿 / 追缴） |
| POST | `/admin/users/{account_id}/delete` | admin(rbac) | path(account_id:str!); body(retention_days:?, reason:?) | AdminCustomerUserResp | — |
| POST | `/admin/users/{account_id}/disable` | admin(rbac) | path(account_id:str!); body(reason:?) | AdminCustomerUserResp | — |
| POST | `/admin/users/{account_id}/enable` | admin(rbac) | path(account_id:str!) | AdminCustomerUserResp | — |
| POST | `/admin/users/{account_id}/sessions/revoke` | admin(rbac) | path(account_id:str!) | RevokeCustomerUserSessionsResp | — |
