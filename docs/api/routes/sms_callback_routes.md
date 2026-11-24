# sms_callback_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/sms_callback_routes.py`
- 路由数：1
- 鉴权分布：public 1

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| POST | `/sms/tx-callback/{callback_secret}` | public | path(callback_secret:str!); body(PhoneNumber:?, phone:?, Mobile:?, ReplyContent:?, content:?, Reply:?) | {accepted, handled, injected, reason, resolved} | 腾讯云「回复回调」入口：短信上行 → 短码决议 / 自由文本注入会话 |
