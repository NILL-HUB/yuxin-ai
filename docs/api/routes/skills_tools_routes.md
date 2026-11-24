# skills_tools_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/skills_tools_routes.py`
- 路由数：12
- 鉴权分布：user 10、public 2

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/api-tools` | user | query(current_page:int, page_size:int, search_word:?) | {list, paginator} | async 获取 API 工具提供者分页列表 |
| GET | `/api-tools/{provider_id}` | user | path(provider_id:str!) | GetApiToolProviderResp | async 获取 API 工具提供者原始信息 |
| GET | `/api-tools/{provider_id}/tools/{tool_name}` | user | path(provider_id:str!, tool_name:str!) | GetApiToolResp | async 获取指定提供者+工具名详情 |
| GET | `/builtin-tools` | user | — | unknown | async 获取全部内置工具信息 |
| GET | `/builtin-tools/categories` | user | — | unknown | async 获取全部内置提供商分类 |
| GET | `/builtin-tools/{provider_name}/icon` | public | path(provider_name:str!) | unknown | async 获取提供商图标（返回图片或跳转 URL） |
| GET | `/builtin-tools/{provider_name}/tools/{tool_name}` | user | path(provider_name:str!, tool_name:str!) | unknown | async 获取指定提供商+工具的信息 |
| GET | `/skills` | user | query(current_page:int, page_size:int, search_word:?, category:?) | {list, paginator} | async 获取技能包分页列表 |
| GET | `/skills/categories` | user | — | GetSkillsCategoriesResp | async 获取技能分类统计 |
| GET | `/skills/{skill_id}` | user | path(skill_id:str!) | SkillPackageResp | async 获取技能包详情 |
| GET | `/skills/{skill_id}/icon` | public | path(skill_id:str!) | unknown | async 获取技能包图标 |
| GET | `/skills/{skill_id}/versions` | user | path(skill_id:str!) | {list} | async 获取技能包版本历史 |
