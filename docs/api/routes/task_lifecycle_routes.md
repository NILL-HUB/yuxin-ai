# task_lifecycle_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/task_lifecycle_routes.py`
- 路由数：2
- 鉴权分布：user 2

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| POST | `/conversations/{conversation_id}/tasks/{task_session_id}/messages` | user | path(conversation_id:str!, task_session_id:str!); body(message:?) | unknown | 给子任务追加消息：运行中排队，任务结束后由「继续」消费 |
| POST | `/conversations/{conversation_id}/tasks/{task_session_id}/resume` | user | path(conversation_id:str!, task_session_id:str!); body(instruction:?) | unknown | 在子会话里继续一个已结束的子任务 |
