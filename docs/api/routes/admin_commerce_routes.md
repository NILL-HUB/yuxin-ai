# admin_commerce_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/admin_commerce_routes.py`
- 路由数：10
- 鉴权分布：admin(order:view) 2、admin(payment_config:manage) 2、admin(order:manage) 1、admin(payment_config:read) 1、admin(refund:view) 1、admin(refund:manage) 1、admin(withdraw:view) 1、admin(withdraw:manage) 1

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/admin/orders` | admin(order:view) | query(current_page:int, page_size:int) | unknown | — |
| GET | `/admin/orders/{order_id}` | admin(order:view) | path(order_id:str!) | unknown | — |
| POST | `/admin/orders/{order_id}/close` | admin(order:manage) | path(order_id:str!) | unknown | — |
| GET | `/admin/payment-configs` | admin(payment_config:read) | — | {list} | — |
| PUT | `/admin/payment-configs/{provider}` | admin(payment_config:manage) | path(provider:str!) | {enabled, provider} | — |
| POST | `/admin/payment-configs/{provider}/enabled` | admin(payment_config:manage) | path(provider:str!) | {enabled, provider} | — |
| GET | `/admin/refunds` | admin(refund:view) | query(current_page:int, page_size:int) | unknown | — |
| POST | `/admin/refunds/{refund_id}/{action}` | admin(refund:manage) | path(refund_id:str!, action:str!) | {channel_message, channel_status, consumed_credits, deducted_amount, id, refund_amount, refund_channel, refund_no, status} | — |
| GET | `/admin/withdrawals` | admin(withdraw:view) | query(current_page:int, page_size:int) | unknown | — |
| POST | `/admin/withdrawals/{withdraw_id}/{action}` | admin(withdraw:manage) | path(withdraw_id:str!, action:str!) | {id, status} | — |
