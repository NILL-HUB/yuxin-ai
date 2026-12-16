# file_center_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/file_center_routes.py`
- 路由数：13
- 鉴权分布：user 13

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/space/files` | user | query(parent_id:?) | FileCenterChildrenSchema | — |
| GET | `/space/files/all` | user | query(page:int, page_size:int, keyword:?, source:?) | unknown | — |
| POST | `/space/files/folders` | user | — | FileCenterEntrySchema | — |
| POST | `/space/files/import` | user | — | FileCenterEntrySchema | — |
| POST | `/space/files/upload` | user | — | FileCenterEntrySchema | 用户主动上传文件到文件中心（multipart：file + 可选 parent_id） |
| DELETE | `/space/files/{entry_id}` | user | path(entry_id:str!) | unknown | — |
| PATCH | `/space/files/{entry_id}` | user | path(entry_id:str!) | FileCenterEntrySchema | — |
| POST | `/space/files/{entry_id}/add-to-knowledge-base` | user | path(entry_id:str!) | unknown | — |
| POST | `/space/files/{entry_id}/content` | user | path(entry_id:str!) | unknown | 保存文本编辑为当前版本（双快照：原始版本保留、base_version 乐观锁防覆盖） |
| GET | `/space/files/{entry_id}/knowledge-options` | user | path(entry_id:str!) | unknown | — |
| POST | `/space/files/{entry_id}/ops` | user | path(entry_id:str!) | unknown | 应用结构化编辑操作（工作台可视化编辑器用；与 edit_document 工具同一引擎） |
| POST | `/space/files/{entry_id}/restore-original` | user | path(entry_id:str!) | unknown | 用原始快照覆盖当前内容（双快照模型） |
| GET | `/space/files/{entry_id}/structure` | user | path(entry_id:str!) | unknown | 读取办公文档的结构化内容（工作台表格/幻灯片编辑器用；含 base_version） |
