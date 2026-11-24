# web_push_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/web_push_routes.py`
- 路由数：5
- 鉴权分布：user 5

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/push/vapid-public-key` | user | — | unknown | — |
| GET | `/push/web-status` | user | — | unknown | — |
| POST | `/push/web-subscribe` | user | body(keys:?, endpoint:?, p256dh:?, auth:?) | unknown | — |
| POST | `/push/web-test` | user | — | unknown | 给当前账号发一条测试推送（需已订阅；用于联调开关是否真的生效） |
| DELETE | `/push/web-unsubscribe` | user | query(endpoint:?); body(endpoint:?) | unknown | — |
