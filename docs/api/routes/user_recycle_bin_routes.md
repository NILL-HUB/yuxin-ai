# user_recycle_bin_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/user_recycle_bin_routes.py`
- 路由数：6
- 鉴权分布：user 6

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/space/recycle-bin` | user | query(page:int, page_size:int, resource_type:?, search_word:?, deleted_by_type:?, status:?) | RecycleBinListSchema | — |
| DELETE | `/space/recycle-bin/expired` | user | — | unknown | 一键清理当前账号已销毁（expired）的回收站记录，终止无限堆积 |
| GET | `/space/recycle-bin/overview` | user | query(resource_type:?, search_word:?, deleted_by_type:?, status:?) | unknown | — |
| DELETE | `/space/recycle-bin/{item_id}` | user | path(item_id:int!) | unknown | 用户主动彻底删除回收站条目（不可恢复），立即释放云端容量 |
| GET | `/space/recycle-bin/{item_id}` | user | path(item_id:int!) | RecycleBinDetailSchema | — |
| POST | `/space/recycle-bin/{item_id}/restore` | user | path(item_id:int!) | RecycleBinDetailSchema | — |
