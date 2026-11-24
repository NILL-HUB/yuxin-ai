# admin_routes_2 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/admin_routes_2.py`
- 路由数：33
- 鉴权分布：admin(rbac) 33

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/system-knowledge` | admin(rbac) | query(page:int, page_size:int, search_word:?) | SystemKnowledgeListResp | — |
| POST | `/admin/system-knowledge` | admin(rbac) | body(name:?, description:?, visibility_scope:?) | SystemKnowledgeResp | — |
| DELETE | `/admin/system-knowledge/{knowledge_base_id}` | admin(rbac) | path(knowledge_base_id:str!); body(retention_days:?) | {id} | — |
| GET | `/admin/system-knowledge/{knowledge_base_id}` | admin(rbac) | path(knowledge_base_id:str!) | SystemKnowledgeResp | — |
| POST | `/admin/system-knowledge/{knowledge_base_id}` | admin(rbac) | path(knowledge_base_id:str!); body(name:?, description:?, enabled:?, visibility_scope:?) | SystemKnowledgeResp | — |
| GET | `/admin/system-knowledge/{knowledge_base_id}/documents` | admin(rbac) | path(knowledge_base_id:str!); query(current_page:int, page_size:int, search_word:?) | unknown | — |
| POST | `/admin/system-knowledge/{knowledge_base_id}/documents/text` | admin(rbac) | path(knowledge_base_id:str!); body(content:?, name:?) | {id, name} | — |
| POST | `/admin/system-knowledge/{knowledge_base_id}/documents/upload` | admin(rbac) | path(knowledge_base_id:str!) | {id, name} | — |
| DELETE | `/admin/system-knowledge/{knowledge_base_id}/documents/{document_id}` | admin(rbac) | path(knowledge_base_id:str!, document_id:str!); body(retention_days:?) | null | — |
| GET | `/admin/system-knowledge/{knowledge_base_id}/documents/{document_id}` | admin(rbac) | path(knowledge_base_id:str!, document_id:str!) | GetKnowledgeDocumentResp | — |
| POST | `/admin/system-knowledge/{knowledge_base_id}/documents/{document_id}` | admin(rbac) | path(knowledge_base_id:str!, document_id:str!); body(content:?, name:?) | {id, name} | — |
| GET | `/admin/system-knowledge/{knowledge_base_id}/documents/{document_id}/segments` | admin(rbac) | path(knowledge_base_id:str!, document_id:str!); query(current_page:int, page_size:int, search_word:?) | unknown | — |
| POST | `/admin/system-knowledge/{knowledge_base_id}/hit-test` | admin(rbac) | path(knowledge_base_id:str!); body(k:?, query:?, retrieval_strategy:?, score:?) | unknown | — |
| GET | `/admin/workflows` | admin(rbac) | query(current_page:int, page_size:int, search:?, status:?) | AdminWorkflowPageResp | — |
| POST | `/admin/workflows` | admin(rbac) | body(name:?, task_keywords:?, tool_call_name:str, icon:str, description:str) | {id} | — |
| POST | `/admin/workflows/batch/offline` | admin(rbac) | body(workflow_ids:?) | BatchOperationResp | — |
| POST | `/admin/workflows/batch/publish` | admin(rbac) | body(workflow_ids:?) | BatchOperationResp | — |
| GET | `/admin/workflows/components` | admin(rbac) | query(days:?) | unknown | 工作流组件目录：契约（输入/输出/错误码）+ 近 N 天调用与成功率 |
| POST | `/admin/workflows/import` | admin(rbac) | query(overwrite_name:str); body(json_data:?, overwrite_name:bool, format:?) | ImportWorkflowResp | — |
| DELETE | `/admin/workflows/{workflow_id}` | admin(rbac) | path(workflow_id:str!); body(retention_days:?) | null | — |
| GET | `/admin/workflows/{workflow_id}` | admin(rbac) | path(workflow_id:str!) | AdminWorkflowResp | — |
| PATCH | `/admin/workflows/{workflow_id}` | admin(rbac) | path(workflow_id:str!); body(task_keywords:?, status:?) | AdminWorkflowResp | — |
| POST | `/admin/workflows/{workflow_id}/debug` | admin(rbac) | path(workflow_id:str!) | SSE | 管理员调试工作流（SSE 流式）：不校验用户端归属 |
| GET | `/admin/workflows/{workflow_id}/draft-graph` | admin(rbac) | path(workflow_id:str!) | unknown | — |
| POST | `/admin/workflows/{workflow_id}/draft-graph` | admin(rbac) | path(workflow_id:str!) | null | — |
| GET | `/admin/workflows/{workflow_id}/export` | admin(rbac) | path(workflow_id:str!); query(include_versions:str) | unknown | — |
| POST | `/admin/workflows/{workflow_id}/offline` | admin(rbac) | path(workflow_id:str!) | null | — |
| POST | `/admin/workflows/{workflow_id}/publish` | admin(rbac) | path(workflow_id:str!); body(summary:?) | null | — |
| PUT | `/admin/workflows/{workflow_id}/system-protection` | admin(rbac) | path(workflow_id:str!); body(enabled:?, reason:?) | unknown | 解除/恢复系统内置工作流保护（仅超级管理员 + 必填原因 + 审计） |
| GET | `/admin/workflows/{workflow_id}/versions` | admin(rbac) | path(workflow_id:str!) | WorkflowVersionListResp | — |
| POST | `/admin/workflows/{workflow_id}/versions/{version_id}/approve` | admin(rbac) | path(workflow_id:str!, version_id:str!); body(comment:?) | null | 审批通过组件版本：切换线上图并设为当前发布 |
| POST | `/admin/workflows/{workflow_id}/versions/{version_id}/reject` | admin(rbac) | path(workflow_id:str!, version_id:str!); body(comment:?) | null | 驳回组件版本（线上图保持不变） |
| POST | `/admin/workflows/{workflow_id}/versions/{version_id}/rollback` | admin(rbac) | path(workflow_id:str!, version_id:str!) | null | — |
