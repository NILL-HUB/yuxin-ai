# commerce_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/commerce_routes.py`
- 路由数：25
- 鉴权分布：user 21、public 4

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/account/balance` | user | — | unknown | — |
| GET | `/auto-renewals` | user | — | AutoRenewalListResp | — |
| POST | `/auto-renewals` | user | body(plan_id:?, pay_method:?) | {id, pay_method, plan_id, plan_type, status} | — |
| POST | `/auto-renewals/{renewal_id}/{action}` | user | path(renewal_id:str!, action:str!) | {id, status} | — |
| GET | `/balance/transactions` | user | query(current_page:int, page_size:int) | unknown | 当前账号的余额流水（分页，倒序） |
| POST | `/balance/withdraw` | user | body(amount:?, account_name:?, bank_card_no:?, bank_name:?, phone:?) | WithdrawResp | — |
| GET | `/balance/withdrawals` | user | query(current_page:int, page_size:int) | WithdrawListResp | — |
| POST | `/balance/withdrawals/{withdraw_id}/cancel` | user | path(withdraw_id:str!) | WithdrawResp | — |
| GET | `/distribution/commissions` | user | query(current_page:int, page_size:int) | CommissionListResp | — |
| GET | `/distribution/me` | user | — | MyDistributionResp | — |
| GET | `/distribution/qrcode` | user | — | {share_url} | 返回分享二维码 PNG；qrcode 库未安装时返回分享链接文本 |
| PUT | `/distribution/referral-code` | user | body(code:?) | MyDistributionResp | — |
| GET | `/distribution/subordinates` | user | query(current_page:int, page_size:int) | SubordinateListResp | — |
| GET | `/orders` | user | query(current_page:int, page_size:int) | OrderListResp | — |
| POST | `/orders` | user | body(plan_id:?, pay_method:?, client_channel:?) | OrderCreateResultResp | — |
| GET | `/orders/{order_no}` | user | path(order_no:str!) | OrderResp | — |
| POST | `/orders/{order_no}/cancel` | user | path(order_no:str!) | OrderResp | — |
| POST | `/orders/{order_no}/mock-paid` | public | path(order_no:str!) | OrderResp | 本地联调：模拟在线支付成功（仅 ALLOW_MOCK_PAYMENT 开启时生效） |
| POST | `/orders/{order_no}/sync` | user | path(order_no:str!) | OrderResp | 主动向渠道查单并同步状态（支付回调丢失时的兜底） |
| GET | `/payment-methods` | public | — | unknown | — |
| POST | `/payments/notify/{provider}` | public | path(provider:str!) | unknown | 支付网关异步回调：微信（JSON body + Wechatpay-* 头）与支付宝（表单）走真实验签 |
| GET | `/plans` | public | query(current_page:int, page_size:int) | unknown | — |
| GET | `/refunds` | user | query(current_page:int, page_size:int) | RefundListResp | — |
| POST | `/refunds` | user | body(order_no:?, reason:?) | {consumed_credits, deducted_amount, id, order_no, refund_amount, status} | — |
| GET | `/refunds/preview` | user | query(order_no:?) | unknown | 退款折算预览：按当前算力汇率给出消耗扣除与实际退款金额 |
