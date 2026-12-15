# chunked_upload_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/chunked_upload_routes.py`
- 路由数：6
- 鉴权分布：user 6

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| POST | `/space/chunked-uploads/abort` | user | body(session_id:?) | null | 放弃上传并清理暂存 |
| POST | `/space/chunked-uploads/chunk` | user | — | unknown | 上传单个分片 |
| POST | `/space/chunked-uploads/complete` | user | body(session_id:?, knowledge_base_id:str, partition_id:str) | unknown | 合并分片并（可选）创建知识库文档 |
| POST | `/space/chunked-uploads/init` | user | body(total_size:?, chunk_size:?, total_chunks:?, fingerprint:str, filename:?); +dynamic | unknown | 初始化分片会话（含秒传判定） |
| POST | `/space/chunked-uploads/instant` | user | body(upload_file_id:?, fingerprint:str, knowledge_base_id:str, partition_id:str) | unknown | 秒传：按既有文件复制一份并（可选）创建知识库文档 |
| GET | `/space/chunked-uploads/{session_id}/status` | user | path(session_id:str!) | unknown | 查询会话进度（断点续传） |
