# knowledge_mcp_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/knowledge_mcp_routes.py`
- 路由数：61
- 鉴权分布：user 55、public 6

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/external-data-sources` | user | query(status:?) | {items, total} | async 获取外部数据源列表 |
| POST | `/external-data-sources` | user | body(knowledge_base_id:?, source_name:?, source_type:?, config:?) | unknown | async 创建外部数据源连接 |
| DELETE | `/external-data-sources/{data_source_id}` | user | path(data_source_id:str!); body(retention_days:?, agent_id:?) | {deleted} | async 删除外部数据源连接（进入回收站，可指定留存天数；agent 代删默认 7 天） |
| GET | `/external-data-sources/{data_source_id}` | user | path(data_source_id:str!) | unknown | async 获取外部数据源详情 |
| POST | `/external-data-sources/{data_source_id}/authorize` | user | path(data_source_id:str!); body(auth_config:?) | unknown | async 授权外部数据源 |
| POST | `/external-data-sources/{data_source_id}/sync` | user | path(data_source_id:str!) | ExternalDataSourceSyncResp | async 手动同步外部数据源 |
| GET | `/mcp-providers` | user | query(current_page:int, page_size:int, search_word:?) | {list, paginator} | async 获取个人 MCP 分页列表 |
| GET | `/mcp-providers/categories` | user | — | GetMcpCategoriesResp | async 获取个人空间 MCP 分类列表 |
| GET | `/mcp-providers/{provider_id}` | user | path(provider_id:str!) | McpProviderResp | async 获取个人 MCP 详情 |
| GET | `/space/knowledge-bases` | user | query(current_page:int, page_size:int, search_word:?) | {list, paginator} | async 获取用户端知识库分页列表 |
| POST | `/space/knowledge-bases` | user | body(name:?, description:str, icon:str, base_type:str, partition_mode:str, storage_location:?, local_root:str) | null | async 创建用户端知识库 |
| POST | `/space/knowledge-bases/generate-icon-preview` | user | body(name:?, description:?) | {icon} | async 生成知识库图标预览 |
| GET | `/space/knowledge-bases/tags` | user | — | unknown | 列出当前账号的标签（知识库素材打标选择器） |
| POST | `/space/knowledge-bases/tags` | user | body(name:?) | {id, name} | 创建当前账号的自定义标签（同名幂等） |
| GET | `/space/knowledge-bases/{knowledge_base_id}` | user | path(knowledge_base_id:str!) | GetKnowledgeBaseResp | async 获取知识库详情 |
| POST | `/space/knowledge-bases/{knowledge_base_id}` | user | path(knowledge_base_id:str!); body(enabled:?, auto_collect_artifacts:?, name:str, description:str, icon:str, storage_location:str) | null | async 更新知识库 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/backfill-artifacts` | user | path(knowledge_base_id:str!) | unknown | 把文件中心历史产物补录进「我的资产」（用户手动触发，幂等） |
| POST | `/space/knowledge-bases/{knowledge_base_id}/delete` | user | path(knowledge_base_id:str!); body(retention_days:?, agent_id:?) | unknown | async 删除知识库（进入回收站，可指定留存天数；agent 代删默认 7 天） |
| GET | `/space/knowledge-bases/{knowledge_base_id}/documents` | user | path(knowledge_base_id:str!); query(current_page:int, page_size:int, search_word:?, image_group_id:?, partition_id:?, status:?, media_type:?) | {list, paginator} | async 获取知识库文档分页列表 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/documents/local-import` | user | path(knowledge_base_id:str!); body(paths:?) | {count, documents} | 桌面端本机导入：登记已复制到库根目录的文件（不上传云端、不计配额） |
| POST | `/space/knowledge-bases/{knowledge_base_id}/documents/upload` | user | path(knowledge_base_id:str!) | null | async 上传文档到知识库 |
| GET | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}` | user | path(knowledge_base_id:str!, document_id:str!) | GetKnowledgeDocumentResp | async 获取文档详情 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}/delete` | user | path(knowledge_base_id:str!, document_id:str!); body(retention_days:?, agent_id:?) | unknown | async 删除文档（进入回收站，可指定留存天数；agent 代删默认 7 天） |
| GET | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}/image-groups` | user | path(knowledge_base_id:str!, document_id:str!) | unknown | 列出素材所属的图片组 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}/l2` | user | path(knowledge_base_id:str!, document_id:str!); body(start_sec:?, end_sec:?) | null | async 触发某素材的 L2 深度解析（按需，不做定时轮询） |
| POST | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}/reassemble` | user | path(knowledge_base_id:str!, document_id:str!); body(clips:?, name:?) | {task_id} | async 按时间线编排重建视频（成片编辑器提交入口） |
| POST | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}/reparse` | user | path(knowledge_base_id:str!, document_id:str!) | unknown | async 重新解析失败/卡住的文档（复用索引 Celery 任务，I-021） |
| GET | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}/segments` | user | path(knowledge_base_id:str!, document_id:str!); query(current_page:int, page_size:int, search_word:?) | {list, paginator} | async 获取文档片段分页列表 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}/segments/{segment_id}` | user | path(knowledge_base_id:str!, document_id:str!, segment_id:str!); body(enabled:?, content:?) | null | async 更新文档片段 |
| GET | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}/tags` | user | path(knowledge_base_id:str!, document_id:str!) | unknown | async 列出素材标签 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}/tags` | user | path(knowledge_base_id:str!, document_id:str!); body(tag_id:?) | {id} | async 为素材打标签 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}/tags/suggest` | user | path(knowledge_base_id:str!, document_id:str!); body(apply:?) | {applied, suggestions} | 自动打标建议：从当前账号已有标签中推荐相关标签，apply=true 时直接添加 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}/tags/{tag_id}/delete` | user | path(knowledge_base_id:str!, document_id:str!, tag_id:str!) | null | async 移除素材标签 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/documents/{document_id}/update` | user | path(knowledge_base_id:str!, document_id:str!); body(name:?, partition_id:?) | {id, name, partition_id} | 更新素材名称/所属分区 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/hit` | user | path(knowledge_base_id:str!); body(score:?, k:?, query:?, retrieval_strategy:?) | unknown | async 知识库召回测试 |
| GET | `/space/knowledge-bases/{knowledge_base_id}/image-groups` | user | path(knowledge_base_id:str!) | unknown | 列出知识库图片组 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/image-groups` | user | path(knowledge_base_id:str!); body(name:?, document_ids:?, description:?) | {description, id, item_count, name} | 创建图片组（可同时指定图片素材列表） |
| POST | `/space/knowledge-bases/{knowledge_base_id}/image-groups/{group_id}` | user | path(knowledge_base_id:str!, group_id:str!); body(name:?, description:?, cover_document_id:?) | {cover_document_id, description, id, name} | 更新图片组名称/描述/封面 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/image-groups/{group_id}/delete` | user | path(knowledge_base_id:str!, group_id:str!) | null | 删除图片组（不删除组内图片素材） |
| GET | `/space/knowledge-bases/{knowledge_base_id}/image-groups/{group_id}/items` | user | path(knowledge_base_id:str!, group_id:str!) | unknown | 列出图片组内素材 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/image-groups/{group_id}/items` | user | path(knowledge_base_id:str!, group_id:str!); body(document_id:?, sort_order:?, caption:?) | {document_id, id} | 把图片素材加入图片组 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/image-groups/{group_id}/items/{document_id}/delete` | user | path(knowledge_base_id:str!, group_id:str!, document_id:str!) | null | 把图片素材从图片组移除（不删除素材） |
| GET | `/space/knowledge-bases/{knowledge_base_id}/partitions` | user | path(knowledge_base_id:str!) | unknown | async 列出知识库分区（两级树，供前端导航） |
| POST | `/space/knowledge-bases/{knowledge_base_id}/partitions` | user | path(knowledge_base_id:str!); body(sort_order:?, name:?, parent_id:?, partition_key:?, description:?) | {id, name} | async 创建知识库分区（最多两级） |
| POST | `/space/knowledge-bases/{knowledge_base_id}/partitions/{partition_id}/delete` | user | path(knowledge_base_id:str!, partition_id:str!) | null | async 删除分区（分区非空时拒绝） |
| POST | `/space/knowledge-bases/{knowledge_base_id}/regenerate-icon` | user | path(knowledge_base_id:str!) | {icon} | async 重新生成知识库图标 |
| GET | `/space/knowledge-bases/{knowledge_base_id}/tags` | user | path(knowledge_base_id:str!) | unknown | 列出知识库板块级标签 |
| POST | `/space/knowledge-bases/{knowledge_base_id}/tags` | user | path(knowledge_base_id:str!); body(tag_id:?) | {id} | 为知识库板块打标签（仅允许当前账号自己的标签） |
| POST | `/space/knowledge-bases/{knowledge_base_id}/tags/{tag_id}/delete` | user | path(knowledge_base_id:str!, tag_id:str!) | null | 移除知识库板块标签 |
| GET | `/space/storage/knowledge-bases` | user | query(page:int, page_size:int, search_word:?) | unknown | async 按知识库拆分存储占用（用量卡片 drill-down） |
| GET | `/space/storage/usage` | user | — | unknown | async 获取用户端存储用量概览（供用量面板） |
| GET | `/space/system-knowledge-bases` | user | — | {list} | async 列出对 Agent 可读的系统知识库 |
| GET | `/subtasks/{request_id}` | public | path(request_id:str!) | unknown | async 查询一次 Agent 执行的子任务实时状态（Hermes /agents 对齐） |
| POST | `/subtasks/{request_id}/cancel` | public | path(request_id:str!) | {cancelled, reason} | async 取消一次 Agent 执行（公共子代理生命周期 API） |
| POST | `/subtasks/{request_id}/redirect` | public | path(request_id:str!); body(message:?) | {redirected, request_id} | async 执行中纠正：向一次执行注入用户新指令（任意工具执行阶段） |
| GET | `/tool-confirmations` | user | query(current_page:int, page_size:int, status:?) | unknown | async 获取工具确认列表 |
| POST | `/tool-confirmations` | user | body(tool_name:?, tool_input:?, spent_credits:?, risk_level:?, reason:?, target_system:?, target_environment:?, execution_summary:?, impact_scope:?, rollback_strategy:?, audit_hint:?) | unknown | async 创建工具确认 |
| GET | `/tool-confirmations/{confirmation_id}` | user | path(confirmation_id:str!) | unknown | async 获取工具确认详情 |
| POST | `/tool-confirmations/{confirmation_id}/cancel` | public | path(confirmation_id:str!) | unknown | async 取消工具执行 |
| POST | `/tool-confirmations/{confirmation_id}/confirm` | public | path(confirmation_id:str!); body(remember:?) | unknown | 确认工具执行；body.remember=true 时同时写入「以后不再询问」授权 |
| POST | `/tool-confirmations/{confirmation_id}/redirect` | public | path(confirmation_id:str!); body(message:?) | {confirmation_id, redirected} | async 执行中纠正：确认等待期把用户新消息注入当前轮 |
