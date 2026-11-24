# push_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/push_routes.py`
- 路由数：2
- 鉴权分布：user 2

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| POST | `/push/devices/register` | user | body(platform:?, provider:?, token:?) | unknown | 注册/刷新推送令牌（幂等：同账号同通道同令牌置 enabled） |
| POST | `/push/devices/unregister` | user | body(provider:?, token:?) | unknown | 停用推送令牌（登出/换机；不存在时按成功返回，幂等） |
