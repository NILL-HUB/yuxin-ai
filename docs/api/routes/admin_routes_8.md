# admin_routes_8 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/admin_routes_8.py`
- 路由数：79
- 鉴权分布：admin(rbac) 59、admin(system_config:manage) 17、admin(tool_governance:read) 1、admin(orchestration_flag:read) 1、admin(orchestration_flag:update) 1

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/approval-insights` | admin(tool_governance:read) | query(days:int) | unknown | — |
| GET | `/admin/audit-logs` | admin(rbac) | query(current_page:int, page_size:int, action:?, resource_type:?, admin_user_id:?, start_time:int, end_time:int) | AuditLogPageResp | — |
| GET | `/admin/audit-logs/overview` | admin(rbac) | query(action:?, resource_type:?, start_time:int, end_time:int) | unknown | — |
| GET | `/admin/builtin-tools` | admin(rbac) | — | unknown | — |
| GET | `/admin/builtin-tools/categories` | admin(rbac) | — | unknown | — |
| GET | `/admin/builtin-tools/credential-providers` | admin(rbac) | — | {list} | — |
| PUT | `/admin/builtin-tools/credential-providers/{provider_name}` | admin(rbac) | path(provider_name:str!); body(credentials:?) | unknown | — |
| POST | `/admin/builtin-tools/credential-providers/{provider_name}/probe` | admin(rbac) | path(provider_name:str!) | unknown | — |
| GET | `/admin/builtin-tools/{tool_id}` | admin(rbac) | path(tool_id:str!) | unknown | — |
| PATCH | `/admin/builtin-tools/{tool_id}` | admin(rbac) | path(tool_id:str!) | unknown | — |
| GET | `/admin/cost-stats/by-dimension` | admin(rbac) | query(dimension:?, start_at:int, end_at:int, limit:int) | CostStatsByDimensionResp | — |
| GET | `/admin/cost-stats/overview` | admin(rbac) | query(start_at:int, end_at:int) | CostStatsOverviewResp | — |
| GET | `/admin/cost-stats/timeseries` | admin(rbac) | query(granularity:?, start_at:int, end_at:int, tz_offset_minutes:int) | CostStatsTimeseriesResp | — |
| GET | `/admin/desktop-client-config` | admin(system_config:manage) | — | {configs} | — |
| PUT | `/admin/desktop-client-config` | admin(system_config:manage) | body(configs:?) | {configs} | — |
| POST | `/admin/desktop-update/check` | admin(system_config:manage) | — | {detail, ok} | 检查更新包目录下是否有可下发的版本（读 latest.yml 解析） |
| GET | `/admin/global-control-config` | admin(system_config:manage) | — | {configs} | — |
| PUT | `/admin/global-control-config` | admin(system_config:manage) | body(configs:?, section:?) | {configs, section} | — |
| POST | `/admin/global-control-config/voice-preview` | admin(system_config:manage) | body(speaker:?, text:?) | {audio, format, sample_rate, speaker} | — |
| GET | `/admin/language-models` | admin(rbac) | — | unknown | — |
| GET | `/admin/language-models/{provider_name}/{model_name}` | admin(rbac) | path(provider_name:str!, model_name:str!) | unknown | — |
| GET | `/admin/mail-config` | admin(system_config:manage) | — | {configs} | — |
| PUT | `/admin/mail-config` | admin(system_config:manage) | body(configs:?) | {configs} | — |
| POST | `/admin/mail-config/test` | admin(system_config:manage) | body(to:?) | {detail, ok} | — |
| GET | `/admin/mcp` | admin(rbac) | query(current_page:int, page_size:int, search_word:?, category:?) | {list, paginator} | — |
| GET | `/admin/openapi/api-keys` | admin(rbac) | query(current_page:int, page_size:int) | {list, paginator} | — |
| POST | `/admin/openapi/api-keys` | admin(rbac) | body(name:?, description:str) | {api_key} | — |
| POST | `/admin/openapi/api-keys/{api_key_id}` | admin(rbac) | path(api_key_id:str!); body(name:?, description:?) | null | — |
| POST | `/admin/openapi/api-keys/{api_key_id}/delete` | admin(rbac) | path(api_key_id:str!) | null | — |
| POST | `/admin/openapi/api-keys/{api_key_id}/is-active` | admin(rbac) | path(api_key_id:str!); body(is_active:bool) | null | — |
| GET | `/admin/orchestration-flags` | admin(orchestration_flag:read) | — | OrchestrationFlagResp | — |
| POST | `/admin/orchestration-flags/{code}` | admin(orchestration_flag:update) | path(code:str!); body(enabled:bool) | OrchestrationFlagResp | — |
| GET | `/admin/orchestration-release-check` | admin(rbac) | — | OrchestrationReleaseCheckResp | — |
| GET | `/admin/proactive-stats` | admin(system_config:manage) | query(days:?) | unknown | P3-13 影子模式全局视图：决策分布 / 影子占比 / 活跃用户 |
| GET | `/admin/prompt-templates` | admin(rbac) | query(category:?) | PromptTemplateListSchema | — |
| DELETE | `/admin/prompt-templates/{prompt_key}` | admin(rbac) | path(prompt_key:str!); body(retention_days:?) | {prompt_key} | — |
| GET | `/admin/prompt-templates/{prompt_key}` | admin(rbac) | path(prompt_key:str!) | PromptTemplateDetailSchema | — |
| PATCH | `/admin/prompt-templates/{prompt_key}` | admin(rbac) | path(prompt_key:str!); body(content:?, description:?, enabled:?) | PromptTemplateDetailSchema | — |
| POST | `/admin/prompt-templates/{prompt_key}/reset` | admin(rbac) | path(prompt_key:str!) | PromptTemplateDetailSchema | — |
| GET | `/admin/public-ai-features` | admin(rbac) | query(category:?, enabled:?, model_type:?, billable:?, deprecated:?) | PublicAIFeatureListSchema | — |
| POST | `/admin/public-ai-features/batch-bind` | admin(rbac) | body(model_config_id:?, fallback_tier:?, model_type:?) | unknown | 一键配置：把某模型类型下所有启用的公共 AI 功能批量绑定到目标模型 |
| POST | `/admin/public-ai-features/batch-bind/preview` | admin(rbac) | body(model_config_id:?, model_type:?) | unknown | 预览批量绑定：返回将受影响的功能清单（不写库） |
| GET | `/admin/public-ai-features/models` | admin(rbac) | query(model_type:?) | {items} | — |
| GET | `/admin/public-ai-features/{feature_key}` | admin(rbac) | path(feature_key:str!) | PublicAIFeatureItemSchema | — |
| PATCH | `/admin/public-ai-features/{feature_key}` | admin(rbac) | path(feature_key:str!) | PublicAIFeatureItemSchema | — |
| GET | `/admin/push-config` | admin(system_config:manage) | — | {configs} | — |
| PUT | `/admin/push-config` | admin(system_config:manage) | body(configs:?) | {configs} | — |
| POST | `/admin/push-config/test` | admin(system_config:manage) | body(provider:?, device_token:?) | {detail, ok} | — |
| POST | `/admin/push-config/vapid` | admin(system_config:manage) | body(rotate:?) | unknown | 生成/轮换 Web Push VAPID 密钥 |
| GET | `/admin/recycle-bin` | admin(rbac) | query(page:int, page_size:int, resource_type:?, search_word:?, deleted_by_type:?, status:?) | RecycleBinListSchema | — |
| DELETE | `/admin/recycle-bin/expired` | admin(rbac) | — | unknown | 一键清理所有已销毁（expired）的回收站记录，终止无限堆积 |
| GET | `/admin/recycle-bin/overview` | admin(rbac) | query(resource_type:?, search_word:?, deleted_by_type:?, status:?) | unknown | — |
| DELETE | `/admin/recycle-bin/{item_id}` | admin(rbac) | path(item_id:int!) | unknown | 管理员主动彻底删除回收站条目（不可恢复），立即释放云端容量 |
| GET | `/admin/recycle-bin/{item_id}` | admin(rbac) | path(item_id:int!) | RecycleBinDetailSchema | — |
| POST | `/admin/recycle-bin/{item_id}/restore` | admin(rbac) | path(item_id:int!) | RecycleBinDetailSchema | — |
| GET | `/admin/routing-logs` | admin(rbac) | query(account_id:?, current_page:int, page_size:int, status:?, agent_id:?, agent_pool:?, tool_name:?, tool_pool:?, model_id:?, key_id:?, invoke_from:?, start_at:?, end_at:?) | RoutingLogPageResp | — |
| GET | `/admin/routing-logs/distribution` | admin(rbac) | query(limit:int, start_at:?, end_at:?, dimension:?) | unknown | — |
| GET | `/admin/routing-logs/retention` | admin(rbac) | — | RoutingLogRetentionResp | — |
| POST | `/admin/routing-logs/retention` | admin(rbac) | body(retention_days:?, redaction_enabled:?) | RoutingLogRetentionResp | — |
| GET | `/admin/routing-logs/stats` | admin(rbac) | query(start_at:?, end_at:?, status:?, invoke_from:?) | unknown | — |
| GET | `/admin/routing-logs/trend` | admin(rbac) | query(start_at:?, end_at:?, granularity:?, status:?, invoke_from:?) | unknown | — |
| GET | `/admin/routing-logs/{log_id}` | admin(rbac) | path(log_id:str!) | RoutingLogResp | 单条路由日志全量详情 |
| GET | `/admin/skills` | admin(rbac) | query(search_word:?, category:?) | {list, paginator} | — |
| GET | `/admin/sms-config` | admin(system_config:manage) | — | {configs} | — |
| PUT | `/admin/sms-config` | admin(system_config:manage) | body(configs:?) | {configs} | — |
| POST | `/admin/sms-config/test` | admin(system_config:manage) | body(to:?) | {detail, ok} | — |
| GET | `/admin/space/system-knowledge-bases` | admin(rbac) | — | {list} | — |
| GET | `/admin/store/builtin-tools` | admin(rbac) | — | unknown | — |
| GET | `/admin/store/builtin-tools/categories` | admin(rbac) | — | unknown | — |
| GET | `/admin/store/builtin-tools/{provider_name}/tools/{tool_name}` | admin(rbac) | path(provider_name:str!, tool_name:str!) | unknown | — |
| GET | `/admin/store/mcp-providers` | admin(rbac) | query(current_page:int, page_size:int, search_word:?, category:?) | {list, paginator} | — |
| GET | `/admin/store/mcp-providers/categories` | admin(rbac) | — | GetMcpCategoriesResp | — |
| GET | `/admin/store/mcp-providers/{provider_key}` | admin(rbac) | path(provider_key:str!) | McpProviderResp | — |
| GET | `/admin/store/skills` | admin(rbac) | query(current_page:int, page_size:int, search_word:?, category:?) | {list, paginator} | — |
| GET | `/admin/store/skills/categories` | admin(rbac) | — | GetSkillsCategoriesResp | — |
| GET | `/admin/store/skills/{skill_id}` | admin(rbac) | path(skill_id:str!) | SkillPackageResp | — |
| GET | `/admin/tool-billing-switches` | admin(rbac) | — | PublicAIFeatureListSchema | 工具计费开关（不是公共 AI 功能） |
| GET | `/admin/tools` | admin(rbac) | — | unknown | — |
| POST | `/admin/upload-files/image` | admin(rbac) | — | {image_url} | — |
