# admin_routes_4 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/admin_routes_4.py`
- 路由数：36
- 鉴权分布：admin(rbac) 36

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/cli` | admin(rbac) | — | {items} | — |
| POST | `/admin/cli` | admin(rbac) | body(tool_schema:?, name:?, command:?, enabled:bool, label:?, description:?, category:?, args:?, env:?, task_keywords:?, timeout_seconds:?) | {id} | — |
| POST | `/admin/cli/test-run` | admin(rbac) | body(tool_schema:?, command:?, args:?, tool_name:?, arguments:?, env:?, timeout_seconds:?) | unknown | 试运行：用未保存的配置执行一次 raw 通道，返回最终命令与输出 |
| DELETE | `/admin/cli/{provider_id}` | admin(rbac) | path(provider_id:str!) | null | — |
| GET | `/admin/cli/{provider_id}` | admin(rbac) | path(provider_id:str!) | unknown | — |
| PUT | `/admin/cli/{provider_id}` | admin(rbac) | path(provider_id:str!) | null | — |
| POST | `/admin/mcp` | admin(rbac) | body(label:str, icon:str, category:str, transport:str, url:str, command:str, timeout_seconds:int, name:?, description:?, headers:?, tool_names:?, args:?, env:?, tool_schema:?, task_keywords:?) | {id} | — |
| GET | `/admin/mcp/categories` | admin(rbac) | — | {categories} | — |
| POST | `/admin/mcp/generate-icon-preview` | admin(rbac) | body(name:?, description:?) | {icon} | 生成 MCP 图标预览（不落库）——admin 配置面专用（用户侧写端点已移除 2026-10-11） |
| POST | `/admin/mcp/import-json` | admin(rbac) | body(config_json:?, overwrite:bool) | unknown | — |
| POST | `/admin/mcp/import-mcp-json` | admin(rbac) | body(config_json:?, overwrite:bool) | unknown | — |
| POST | `/admin/mcp/import-url` | admin(rbac) | body(headers:?, url:?, name:?, description:?, transport:?, category:?, icon:?) | {id} | — |
| POST | `/admin/mcp/preview-url` | admin(rbac) | body(url:?, headers:?, transport:?) | unknown | — |
| POST | `/admin/mcp/resolve-source` | admin(rbac) | — | unknown | 开源探测：判断一个 MCP 应「本地收录」还是「远端直连」 |
| DELETE | `/admin/mcp/{provider_id}` | admin(rbac) | path(provider_id:str!); body(retention_days:?) | null | — |
| GET | `/admin/mcp/{provider_id}` | admin(rbac) | path(provider_id:str!) | McpProviderResp | — |
| PATCH | `/admin/mcp/{provider_id}` | admin(rbac) | path(provider_id:str!); body(label:str, icon:str, category:str, transport:str, url:str, command:str, timeout_seconds:int, name:?, description:?, headers:?, tool_names:?, args:?, env:?, tool_schema:?, task_keywords:?) | null | — |
| POST | `/admin/mcp/{provider_id}/probe` | admin(rbac) | path(provider_id:str!) | unknown | 测试 MCP 连通性：返回是否可达、工具数量与失败原因（不写库） |
| POST | `/admin/mcp/{provider_id}/publish` | admin(rbac) | path(provider_id:str!) | null | — |
| POST | `/admin/mcp/{provider_id}/regenerate-icon` | admin(rbac) | path(provider_id:str!) | {icon} | — |
| POST | `/admin/mcp/{provider_id}/sync` | admin(rbac) | path(provider_id:str!) | unknown | 手动同步 MCP 工具，并回传真实同步结果（失败不再被吞，体检 P0-5） |
| POST | `/admin/mcp/{provider_id}/unpublish` | admin(rbac) | path(provider_id:str!) | null | — |
| POST | `/admin/skills` | admin(rbac) | body(tools:?, tags:?, name:?, label:?, description:?, category:?, icon:?, executor_type:str, enabled:bool, readme:?, skill_code:?, capabilities:?, task_keywords:?, source_key:?) | SkillPackageResp | — |
| GET | `/admin/skills/catalog-packages` | admin(rbac) | — | {list} | — |
| POST | `/admin/skills/import-catalog` | admin(rbac) | body(source_key:?) | SkillPackageResp | — |
| POST | `/admin/skills/import-github` | admin(rbac) | body(github_url:?, overwrite:bool) | unknown | — |
| POST | `/admin/skills/import-json` | admin(rbac) | body(config_json:?, overwrite:bool) | unknown | — |
| POST | `/admin/skills/import-zip` | admin(rbac) | — | unknown | — |
| GET | `/admin/skills/{skill_id}` | admin(rbac) | path(skill_id:str!) | SkillPackageResp | — |
| POST | `/admin/skills/{skill_id}` | admin(rbac) | path(skill_id:str!); body(tools:?, tags:?, name:?, label:?, description:?, category:?, icon:?, executor_type:?, enabled:?, readme:?, skill_code:?, capabilities:?, task_keywords:?) | SkillPackageResp | — |
| POST | `/admin/skills/{skill_id}/delete` | admin(rbac) | path(skill_id:str!); body(retention_days:?) | null | — |
| POST | `/admin/skills/{skill_id}/disable` | admin(rbac) | path(skill_id:str!) | null | — |
| POST | `/admin/skills/{skill_id}/enable` | admin(rbac) | path(skill_id:str!) | null | — |
| POST | `/admin/skills/{skill_id}/rollback` | admin(rbac) | path(skill_id:str!); body(version:?) | null | — |
| POST | `/admin/skills/{skill_id}/sync` | admin(rbac) | path(skill_id:str!) | unknown | — |
| GET | `/admin/skills/{skill_id}/versions` | admin(rbac) | path(skill_id:str!) | {list} | — |
