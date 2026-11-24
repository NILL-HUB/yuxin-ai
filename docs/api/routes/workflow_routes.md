# workflow_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/workflow_routes.py`
- 路由数：17
- 鉴权分布：user 17

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/workflows` | user | query(current_page:int, page_size:int, search_word:?) | {list, paginator} | async 获取工作流分页列表 |
| POST | `/workflows` | user | body(name:?, description:str, icon:str) | {id} | async 创建工作流 |
| POST | `/workflows/generate-icon-preview` | user | body(name:?, description:?) | {icon} | async 生成工作流图标预览 |
| POST | `/workflows/import` | user | query(overwrite_name:str); body(json_data:?, overwrite_name:bool, format:?) | ImportWorkflowResp | async 导入工作流 JSON |
| GET | `/workflows/{workflow_id}` | user | path(workflow_id:str!) | GetWorkflowResp | async 获取工作流详情 |
| POST | `/workflows/{workflow_id}` | user | path(workflow_id:str!); +dynamic | null | async 更新工作流基础信息 |
| POST | `/workflows/{workflow_id}/cancel-publish` | user | path(workflow_id:str!) | null | async 取消发布工作流 |
| POST | `/workflows/{workflow_id}/debug` | user | path(workflow_id:str!) | SSE | async 调试工作流（SSE 流式） |
| POST | `/workflows/{workflow_id}/delete` | user | path(workflow_id:str!); body(retention_days:?, agent_id:?) | null | async 删除工作流（进入回收站，可指定留存天数；agent 代删默认 7 天） |
| GET | `/workflows/{workflow_id}/draft-graph` | user | path(workflow_id:str!) | unknown | async 获取工作流草稿配置 |
| POST | `/workflows/{workflow_id}/draft-graph` | user | path(workflow_id:str!) | null | async 更新工作流草稿图配置 |
| GET | `/workflows/{workflow_id}/export` | user | path(workflow_id:str!); query(include_versions:str) | unknown | async 导出工作流 JSON |
| POST | `/workflows/{workflow_id}/publish` | user | path(workflow_id:str!) | null | async 发布工作流 |
| POST | `/workflows/{workflow_id}/regenerate-icon` | user | path(workflow_id:str!) | {icon} | async 重新生成工作流图标 |
| GET | `/workflows/{workflow_id}/runs` | user | path(workflow_id:str!); query(page:int, page_size:int, status:?, trigger_source:?) | {list, paginator} | async 分页查询工作流执行历史 |
| GET | `/workflows/{workflow_id}/runs/{run_id}` | user | path(workflow_id:str!, run_id:str!) | null | async 获取单条执行记录详情 |
| GET | `/workflows/{workflow_id}/runs/{run_id}/node-executions` | user | path(workflow_id:str!, run_id:str!) | {list} | async 获取执行记录节点回放数据 |
