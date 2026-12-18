# 分销 / 余额 / 订单 / 自动续费 接口文档

> 对应实现：`api/app/http/commerce_routes.py`、`api/app/http/admin_commerce_routes.py`、`api/app/http/account_auth_routes.py`
> 规格：`docs/archive/superpowers-specs/2026-08-28-distribution-balance-system-design.md`（已归档）

## 通用约定

- 统一响应：`{ "code": "success", "message": "", "data": {...} }`。**业务异常默认 HTTP 200 + 非 success code**（前端按 `code` 判定）；参数校验、鉴权、ID 非法等显式场景返回真实 4xx（如 `validate_error` / `invalid_param` / 403），以各端点实现为准。
- 认证：用户侧接口需登录态（Bearer）；管理侧接口需管理员登录态且配齐权限码（RBAC 种子见迁移 `fe1a2b3c4d5e`，其中分销类权限点已由 `q2c3d4e5f6a7` 移除）。
- **账号隔离**：管理员与用户端账号是两套独立身份。管理员 JWT（`realm=admin`）访问用户端接口一律 403；用户端业务（含分销上下级绑定）只能以用户账号操作。
- 分页：`paginator = { "total_record", "total_page", "current_page", "page_size" }`；入参 `current_page`、`page_size`（默认 1 / 20，上限 50；`/plans` 与 `/balance/transactions` 同样夹紧到 1~50）。
- 金额：服务端以 `Decimal` 校验，响应为 Number、两位小数；**套餐 `price` 例外——契约为字符串**（`_money_str` 输出 `"19.90"`，对应前端 `CommercePlan.price: string`），避免 number/string 两种形态并存。
- ID 入参：商业化路由（用户端 + 管理端）统一经 `parse_uuid_param` 解析 UUID；非法 ID 返回 **HTTP 400 + `code=invalid_param`**（不再抛 500）。请求体为 `application/json` 时必须是 JSON 对象，否则全局守卫返回 400 `validate_error`。
- 分销总开关：`ENABLE_DISTRIBUTION`（feature flag，默认关闭）。关闭=邀请码可选 + 不产生新佣金；开启=注册邀请码必填 + 佣金结算生效。

## 一、用户侧接口

### 1. 注册与邀请码

| 方法/路径 | 说明 | 请求 | 响应要点 |
|---|---|---|---|
| `POST /auth/register/direct` | 直接注册 | `{username, password, invite_code?}` | `{access_token, expire_at}` |
| `POST /auth/register/verify` | 邮箱验证码注册 | `{email, password, code, username?, invite_code?}` | `{access_token, expire_at}` |
| `GET /auth/register/invite-info?code=` | 校验邀请码 + 注册必填状态 | — | `{valid, required, inviter_name}` |

邀请码：4–32 位，字母数字 + `-`/`_`，大小写不敏感（统一大写存储）；`?invite=CODE` 进入注册页时前端预填置灰。

| `POST /redeem-codes/redeem` | 卡密兑换 | `{code}` | `{plan, membership?, credit_account}` |

卡密按套餐 `plan_type` 入账：`balance`→余额充值（不返佣）；`membership`→会员时长+套餐额度（返佣）；`credits`→永久算力（返佣）。

### 2. 分销中心

| 方法/路径 | 说明 |
|---|---|
| `GET /distribution/me` | `{referral_code, share_url, superior{id,name}\|null, subordinate_count, high_rate_locked, commission_rate}` |
| `GET /distribution/subordinates?current_page&page_size` | `{list:[{id,name,bound_at,source}], paginator}`（直接下级，一级分销） |
| `GET /distribution/commissions?current_page&page_size` | `{list:[{id,amount,rate,source,source_id,description,created_at}], paginator}` |
| `PUT /distribution/referral-code` | `{code}` → 修改邀请码（唯一/大小写不敏感校验）→ 返回 `me` |
| `GET /distribution/qrcode` | 分享二维码 PNG（未装 qrcode 库则返回 `{share_url}`） |

### 3. 余额与算力

| 方法/路径 | 说明 |
|---|---|
| `GET /account/balance` | `{balance, recharge_balance, commission_balance, total_withdrawn, total_purchased, high_rate_locked, quota_credit, permanent_credit}` |
| `POST /balance/withdraw` | `{amount, account_name, phone, bank_name, bank_card_no}` 申请提现（**单笔 1.00~50000.00 元**，申请即扣余额挂起）→ `{id,amount,status,account_name,bank_name,bank_card_masked,phone_masked,...}`（用户端只回脱敏卡号/手机号） |
| `GET /balance/withdrawals?status&current_page&page_size` | 我的提现记录（脱敏收款信息） |
| `POST /balance/withdrawals/:id/cancel` | 取消待审核提现（金额回余额） |
| `GET /balance/transactions?current_page&page_size` | 余额流水（按 `created_at` 倒序，分页）：`{list:[{id,account_id,amount,balance_after,amount_type,rate,source,source_id,description,created_at}], paginator}`；`created_at` 为秒级时间戳，`rate` 可为 null |

**提现金额校验（单一入口 `WithdrawalService.normalize_amount`，service 与路由共用）**：

- 必须是可解析的 `Decimal` **有限值**：`NaN` / `Infinity` / 超长科学计数法一律拒绝；
- `> 0` 且 `>= 1.00`（`MIN_WITHDRAW_AMOUNT`）、`<= 50000.00`（`MAX_WITHDRAW_AMOUNT`，同时保证落在 `withdrawal_request.amount Numeric(12,2)` 内）；
- 通过后 `quantize(0.01)`；申请时先比对可用余额，再在 `debit()` 内按 `with_for_update` 二次校验，覆盖并发申请；
- 路由层在进入 service 前先调同一校验函数，非法金额返回 400 `validate_error` 而不是 500。
- **提现收款信息（2026-12-19）**：必须填写 `account_name`（持卡人姓名 2-32 字符）、`phone`（11 位手机号，可带 +86/空格/横线）、`bank_name`（开户行 2-64 字符）、`bank_card_no`（16-19 位数字且 Luhn 校验通过）。校验单一入口 `WithdrawalService.normalize_payout_info`（service 与路由共用）。审核通过=管理员线下打款并登记 `payout_note`（打款备注/流水号）。

余额=真金白银（充值+佣金共享），仅用于：购买套餐/算力、提现、自动续费；**不参与算力直接计费**（消费只烧套餐额度→永久算力，双 0 停止并引导充值）。`GET /balance/transactions` 当前是**能力接口**：数据由 `balance_service` 的 credit/debit 全量写入，用户端 UI 暂无调用入口。

### 3.1 会员中心（算力账户概览 + 流水）

**会员生效解析（单一权威：`api/internal/service/membership_resolver.py`）**：一个账号可以同时存在多条会员记录（免费体验卡 + 付费卡、不同来源），「当前会员」按固定规则解析，任何消费方不得自行排序：

1. **生效优先**：`status='active'` 且 `expires_at >= now`；
2. **档位优先**：生效行取套餐价值最高（`plan.price` → `plan.grant_token_credits`），免费/体验卡不可能顶掉付费卡；
3. **确定性**：同价值按 `expires_at` → `created_at` → `id` 倒序，同一份数据恒解析出同一条；
4. 无生效行时返回最近一条（供 UI 展示已过期 → 身份回落「免费用户」）；需要「确实有效」的语义用 `resolve_effective_membership` / `has_active_membership`。

写入侧同样唯一：`activate_or_extend_membership`（兑换卡密与购买订单共用）——同套餐且生效中则顺延到期时间，否则新建一条；**只动本套餐那一条，绝不改写其它套餐的会员行**。

> 背景（2026-10-08 修复）：此前 8 处各写 `order_by(expires_at.desc()).first()`，无档位优先级也无 tie-break；两条 active 行到期时间相同时由 PostgreSQL 任意返回，实测出现「高级会员被免费体验卡顶掉 → 身份显示试用/免费，但到期时间仍是付费卡的 2027、套餐额度也还在」的矛盾态。收敛点：会员摘要/身份、算力额度口径（`credit_service`）、存储与单文件权益（`storage_quota_service`）、分销资格（`distribution_service`）、自动续费（`auto_renewal_service`）、订单续费（`order_service`）、退款回收权益（`refund_service`，改为按 `source/source_id` 精确定位）。

| 方法/路径 | 说明 |
|---|---|
| `GET /membership/summary` | 会员中心聚合概览：`{membership:{id,status,is_active,started_at,expires_at,source,source_id,plan}, credit_account{account_id,balance,total_granted,total_consumed}, recent_transactions[10], recent_tasks[6]}`；`recent_tasks` 按任务聚合返回最近 6 条用户提问任务（每任务=用户消息+扣费合计）。**`is_active` 是「当前身份」唯一权威**：由 `membership_resolver.resolve_current_membership`（生效优先→档位优先→确定性）解析，前端（含移动端）必须直接用它，不得再按 status/expires_at 二次判定——两处判定会分叉出「权益可用但身份免费」的矛盾态（2026-11-17 修复：响应 schema 曾漏透出该字段，移动端据此把高级会员显示成免费用户） |
| `GET /membership/redeem-records` | 卡密兑换记录：`{list:[{code_mask, plan, redeemed_at, membership_expires_at, grant_token_credits}]}` |
| `GET /membership/credit-transactions?page&page_size` | **算力流水（任务级聚合，分页）**：`{list:[{id,amount,transaction_type,source,source_id,description,created_at,ref_id,tx_count,task_message}], total, total_consumed, page, page_size}`；`total_consumed`=账户全部负向流水（消费）绝对值合计，与 `credit_account.total_consumed` 账本一致 |

> 实现：`api/app/http/user_routes_9.py`；任务聚合逻辑在 `RedeemCodeService.list_credit_transactions / _build_task_flow_rows`。**任务口径**：一次用户提问（message）执行期间产生的多笔模型调用扣费归并为一行——`description/task_message`=用户消息原文，`amount`=该任务全部扣费合计（负值），`tx_count`=内部模型调用笔数；充值/到账（redeem_grant/order_grant）各自成行。归属规则=每条消费归到「不晚于其发生时间的最近一条用户提问」，保证「算力流水」与「最近任务消耗」口径一致、可读（修复早期把每笔模型请求拆成 -1/-2 碎片、一屏看不出任务总消耗的问题）。修复背景：早期会员页只读 `summary.recent_transactions`（最近 10 条原始流水）且流水接口直接暴露 credit_transaction 明细，用户看到个位数碎片扣费误以为消耗很少；实际累计消耗（如 NILL 2,226 条模型调用流水 / 2,058 算力，聚合后 487 个任务行）以角标「累计消耗」对照余额账本。

### 4. 套餐 / 统一订单 / 在线支付

| 方法/路径 | 说明 |
|---|---|
| `GET /plans?current_page&page_size` | 可购套餐列表（仅 `status=active` 且未软删，按 `sort_order, created_at` 升序，分页）：`{list:[{id,code,name,description,plan_type,duration_days,grant_token_credits,price,auto_renew_threshold_percent,auto_renew_threshold_days,purchase_limit,purchase_limit_period,quota_refresh_period,auto_renew_default,sort_order,status}], paginator}`；`price` 为两位小数字符串 |
| `GET /payment-methods` | **用户侧可用支付方式（只读）**：`{list:[{provider,name,online}]}`。`balance`（余额）恒在首位；微信/支付宝仅在后台对应渠道 `enabled=true` 时出现（与 `payment_provider_config.enabled` 同步）。会员中心据此动态渲染充值渠道/购买方式，后台停用后用户端不再显示该渠道 |
| `POST /orders` | `{plan_id, pay_method, client_channel?}`；`pay_method=balance/wechat/alipay`。规则：余额充值类订单仅支持在线渠道；直购支持余额/在线；在线渠道需已配置启用。余额即时支付返回 `{order:{...}, payment_params:null}`；在线返回订单 + `payment_params`（形态见下节） |
| `GET /orders?current_page&page_size` | 我的订单：`{list:[{order_no,plan_id,plan_type,amount,pay_method,order_source,status,transaction_id,paid_at,created_at}], paginator}` |
| `GET /orders/:order_no` | 订单详情 |
| `POST /orders/:order_no/cancel` | 取消待支付订单（仅 pending→closed） |
| `POST /orders/:order_no/sync` | **主动查单同步**（支付回调丢失时的兜底）：向渠道 `query_status` 查询，只有 `TRADE_SUCCESS`/`TRADE_FINISHED`/`SUCCESS` 才调 `confirm_paid`；仅对 pending + 在线渠道 + 已启用渠道生效，渠道异常只记 warning 不改状态。`confirm_paid` 幂等，重复调用不会重复发放权益 |
| `POST /orders/:order_no/mock-paid` | 模拟支付成功（仅 `ALLOW_MOCK_PAYMENT=1` 时启用，联调用） |
| `POST /payments/notify/:provider` | 网关异步回调：微信走 v3 AES-GCM 解密 + 平台证书验签，支付宝走 RSA2 验签 |

订单状态：`pending / paid / failed / closed / refunded / refund_hold`；`order_source=normal/auto_renew`。
支付成功即履约+返佣：membership→会员+额度；credits→永久算力；balance 型→余额充值入账（不返佣、不给权益）。

#### 客户端形态与支付形态（`client_channel`）

`client_channel` ∈ `web` / `h5`，决定渠道 API 与返回形态。缺省按 `User-Agent` 推断（含 `android`/`iphone`/`ipad`/`mobile` → `h5`），兜底 `web`。选 `h5` 的理由是**手机上点一下就能唤起微信/支付宝 App**，少一步操作。

| 渠道 | `client_channel` | 渠道接口 | `pay_type` | 返回字段 |
|---|---|---|---|---|
| 支付宝 | `web` | `alipay.trade.page.pay`（`FAST_INSTANT_TRADE_PAY`） | `page` | `pay_url` |
| 支付宝 | `h5` | `alipay.trade.wap.pay`（`QUICK_WAP_WAY` + `quit_url`） | `h5` | `pay_url` |
| 微信 | `web` | `/v3/pay/transactions/native` | `native` | `code_url`（二维码内容） |
| 微信 | `h5` | `/v3/pay/transactions/h5` | `h5` | `pay_url` |

**`pay_type` 不等于「只有一种用法」**，四种形态在手机上都付得了：

| `pay_type` | 原生用法 | 手机上的等价路径 |
|---|---|---|
| `native` | PC 扫码 | 二维码**保存到相册** → 微信/支付宝「扫一扫 → 从相册选取」；或**长按识别** |
| `page` / `h5` | 点按钮跳转 | `pay_url` 本身是 URL，**渲染成二维码**同样可扫/长按/保存；或点按钮唤起 App |

因此收银台（`ui/src/shared/components/PaymentCheckoutModal.vue`）**两种形态都同时给二维码与跳转按钮**（`native` 无 `pay_url` 时只给二维码），不按 `pay_type` 二选一。

- 微信 H5 必须带 `scene_info.payer_client_ip`（取 `X-Forwarded-For` 首段 → `X-Real-IP` → `remote_addr`）与 `h5_info.type=Wap`，否则风控直接拒绝。
- 前端显式传 `client_channel`（`ui/src/shared/services/commerce.ts::resolveClientChannel`）：App 内用系统浏览器打开时 UA 可能被改写，前端明确知道自己跑在什么容器里；后端 UA 推断只是缺省兜底。
- **App 内也走 Web 支付**：用系统浏览器（`Browser.open`）打开支付页，不在 App 内完成支付，因此不触发应用商店内购规则。

### 5. 自动续费（连续包月）

| 方法/路径 | 说明 |
|---|---|
| `POST /auto-renewals` | `{plan_id, pay_method}`（`pay_method=balance` 本轮；微信/支付宝明确"暂未开通"；同套餐重复开通拦截） |
| `GET /auto-renewals` | `{list:[{id,plan_id,plan_name,plan_type,pay_method,status,trigger,threshold_percent,next_renew_at,last_renewed_at,renew_count,fail_count}]}`；`trigger=到期（membership）/余量（credits）` |
| `POST /auto-renewals/:id/pause\|resume\|cancel` | 状态流转；`cancelled` 后不可再操作 |

执行语义：membership=`expires_at-1天` 到期续；credits 余量触发=`permanent_credit ≤ grant×threshold%`（阈值按套餐配置，默认 5%），复购同一套餐；续费走统一订单（`pay_method=balance, order_source=auto_renew`）→扣余额+权益+**即时返佣**；余额不足计 `fail_count`，连续 3 次置 `failed` 并通知；Celery `run_auto_renewal_scan` 每小时兜底。

### 6. 售后退款

**订单权益批次（`credit_entitlement_lot`，2026-12-19 落地）**：
- 每笔算力发放登记一个批次：`source`（`order` / `redeem_code` / `admin_manual_adjust` / 对账调整等）+ `source_id`、`pool`（`quota` 会员套餐额度池 / `permanent` 永久算力池）、`granted_credits`（累计授予；周期刷新累加）、`consumed_credits`（真实消费归属）、`remaining_credits`（当前剩余）、`status`（`active` / `depleted` / `reclaimed` / `expired`）。批次时间为应用层微秒级时间，FIFO 归属顺序按创建先后确定。
- 消费归属：`CreditService` 扣减（quota→permanent）后把实际扣减量按池内批次 `created_at ASC` **FIFO** 记账——会员送的额度记在会员订单的 `quota` 批次，单独充的永久算力包/加油包记在各自 `permanent` 批次，互不混淆；
- 非消费扣减（运营追缴、会员到期/周期作废）只减批次 `remaining_credits`，不增加 `consumed_credits`；
- 周期刷新套餐（`quota_refresh_period=cycle`）：同来源批次累计 `granted_credits += cycle_grant`、`remaining_credits` 重置为当周期额度。

**折算与去向（单一权威 `internal/core/billing/refund_policy.py`，2026-12-19）**：
- **7 天退款窗口（2026-12-19 新增）**：仅支付成功后 7 天内可退款（`REFUND_WINDOW_DAYS=7`，`is_refund_window_open(paid_at)` 含边界时刻）；`preview` 超期返回 `refundable=false`、`not_refundable_reason="refund_window_expired"` 与 `refund_deadline`；`create` / `approve` 超期抛业务错误「订单支付已超过 7 天，无法退款」（先窗口内提交申请、拖到超期再审核也会被拒）；订单列表 `OrderResp` 返回 `refund_deadline`（支付时间 + 7 天）供前端隐藏/禁用超期退款入口。`manual_complete` 仅针对窗口内已审核通过转人工的单，不受 7 天限制（佣金冻结会延长至人工完成，见下）。
- 已消耗算力 = **本订单批次**的 `consumed_credits`（不再用「订单支付后账户全部消费流水」估算）；无算力权益的订单（余额充值/存储扩容包）不建批次、消耗为 0；新订单必有批次，缺失批次但套餐应有授予的历史/异常数据直接拒绝并提示人工核对；
- 汇率取当前 `billing_config.code='credits_per_yuan'`（默认 100，即 1 元 = 100 算力）；
- 扣除金额 = `max(0.10 元, ceil(已消耗算力 ÷ 汇率, 2 位小数))`——哪怕只消耗 1 算力也默认扣 0.10 元；无消耗不扣；
- 实际退款金额 = `max(0, 订单金额 − 扣除金额)`；扣除 ≥ 订单金额则不可退（`refundable=false`）；
- 原路返还：余额支付直购 → 退回余额；微信/支付宝直购 → 自动调用渠道退款接口（`WechatPayAdapter.refund` / `AlipayAdapter.refund`），失败或渠道未启用 → 转 `manual_pending` 待管理员人工退款并登记；余额充值订单（在线充值）→ 先从余额扣回充值金额再原渠道退回（余额不足拒绝）；存储扩容包退款前校验已用容量不超过退款后配额；
- 权益回收：**只回收本订单批次剩余**（`reclaim_lot` 置 `reclaimed`）——会员订单到期其会员并扣减该 `quota` 批次剩余（不动同账户其他订单/卡密的额度）；永久算力包只扣减该 `permanent` 批次剩余（不动其他加油包/充值余额）；存储扩容包置订单 `refunded` 后配额自动减少；已消耗部分已在退款金额折算扣除，不再回收。

| 方法/路径 | 说明 |
|---|---|
| `GET /refunds/preview?order_no=...` | 退款折算预览：`{order_no,order_amount,plan_type,pay_method,grant_credits,consumed_credits,credits_per_yuan,deducted_amount,refund_amount,refundable,not_refundable_reason,refund_deadline}`（超 7 天窗口 `refundable=false` 且 `not_refundable_reason="refund_window_expired"`） |
| `POST /refunds` | `{order_no, reason}` 申请退款（存在 `pending`/`manual_pending` 申请时拒绝）→ `{id,order_no,status,refund_amount,deducted_amount,consumed_credits}` |
| `GET /refunds?current_page&page_size` | `{list:[{id,order_no,plan_type,pay_method,order_status,amount,order_amount,reason,status,review_note,consumed_credits,deducted_amount,refund_amount,refund_channel,refund_no,channel_status,channel_message,created_at}], paginator}` |

退款状态：`pending`（待审核）/ `approved`（完成）/ `rejected`（驳回）/ `manual_pending`（审核通过但渠道退款失败或未启用，待管理员人工退款并登记完成）。

**退款记录统一列表与展示口径（2026-12-19）**：Web `/membership` 与移动 `/m/referral` 的「退款记录」列表（桌面端复用 Web 视图）合并展示两类记录，按时间倒序、用不同标签区分：
- **我的订单退款**：来自 `GET /refunds`（自己的订单退款），标注「我的订单退款」/“My Order Refund”，正金额 `+¥`，展示退款状态；移动 `/m/membership` 的退款记录行同样标注「我的订单退款」；
- **下级退款**：来自 `GET /distribution/commissions` 的 `entry_type=commission_refund` 负数行（下级订单退款导致上级佣金回退），标注「下级退款」/“Subordinate Refund”，负金额 `-¥`，展示下级用户名、订单号与「佣金回退」状态。

同时，前端佣金记录状态文案由「已回扣」统一改为「退款」/“Refund”（含原正向佣金行因下级退款被标记 `clawed_back=true` 的状态）；佣金回退行在佣金记录里显示负数金额与「退款导致佣金回退」来源后缀。

**一单一申请（2026-12-19 真实环境 E2E 修复）**：`return_request.order_id` 为唯一约束，同一订单只允许一条退款申请——
- 已存在 `pending` / `manual_pending` → 业务错误「该订单已有待处理的退款申请」；
- 已存在 `rejected` → 业务错误「该订单的退款申请已被驳回，不能重复提交」（此前直接 INSERT 撞唯一键导致 HTTP 500）；
- 并发双提交竞态 → 第二条 `IntegrityError` 回滚并转业务错误「该订单已有退款申请，请刷新后查看」，不抛 500。

## 二、管理端接口（均需权限码）

> **管理端不提供分销能力（2026-09-14 起）**：分销上下级绑定是**用户端独有**功能，管理员账号不得与用户端混用。此处不再提供 `GET /admin/distribution/*` 与 `PUT /admin/users/:id/superior`；管理员若需使用分销，应完全走用户端注册账号。分销总开关的启停由管理端「编排控制」的功能开关（`ENABLE_DISTRIBUTION`）管理。历史 DB 中残留的 `distribution:view` / `distribution:manage` 权限点由迁移 `q2c3d4e5f6a7` 清理。

| 方法/路径 | 权限码 | 说明 |
|---|---|---|
| `GET /admin/orders?status&order_source&account_id&...` | order:view | 订单列表（含 auto_renew 筛选） |
| `GET /admin/orders/:id` | order:view | 订单详情 |
| `POST /admin/orders/:id/close` | order:manage | 关闭待支付订单（写审计） |
| `GET /admin/withdrawals?status&...` | withdraw:view | 提现申请列表（含完整收款信息 `account_name/phone/bank_name/bank_card_no` 与 `payout_note`） |
| `POST /admin/withdrawals/:id/approve\|reject` | withdraw:manage | `{note?, payout_note?}` 审核（通过=确认已线下打款并记录 `payout_note`；驳回=金额回余额，写审计） |
| `GET /admin/refunds?status&...` | refund:view | 退款申请列表（含订单金额/已消耗算力/折算扣除/退款金额/渠道结果） |
| `POST /admin/refunds/:id/approve\|reject\|manual-complete` | refund:manage | `{note?}`；`approve`=执行折算退款（余额回补或渠道自动退款，失败转 `manual_pending`）+权益回收+佣金回扣（上级余额不足→订单 `refund_hold` 人工）；`manual-complete`=人工退款后登记完成（回收权益、订单置 `refunded`）；写审计 `refund_*` |
| `GET /admin/payment-configs` | payment_config:read | 渠道列表（密钥固定掩码 `******`，不暴露原文长度；未配置自动补占位行） |
| `PUT /admin/payment-configs/:provider` | payment_config:manage | `{name?, configs{app_id,mch_id,mch_key,...}}`；密钥 Fernet 加密落库；未提交/`******` 字段沿用原密文，显式空串清除 |
| `POST /admin/payment-configs/:provider/enabled` | payment_config:manage | `{enabled}` 渠道启停 |

## 三、佣金规则速查

- 一级分销：A 邀请 B，B 的**每次权益购买支付**（卡密兑换权益卡 / 订单支付）按 `rate` 给 A 佣金，单次计税。
- 税率：默认 20%；A 直接下级满 5 人 → 永久锁定 30%（`balance_account.high_rate_locked`，不回退、不追溯既往）。
- 不计税：余额充值 top-up（卡密余额卡/在线充值）、提现、算力消耗、平台赠量、余额购买（购买已在支付时计税）。
- 佣金：订单佣金先入 `balance_account.frozen_balance`（冻结期 = 订单支付后 7 天退款窗口），到期解冻后并入可用 `balance` 才可购买/提现/自动续费；卡密兑换返佣立即进入可用余额。
- 复购循环：佣金→余额→购买→再向 A 的上级计税；自动续费每期同样即时结算。
- 退款回扣（2026-12-19 佣金冻结版）：
  - **佣金到账即冻结**：`membership`/`credits` **订单**支付成功后，上级返佣写入 `balance_account.frozen_balance`（不计入可消费/可提现的 `balance`），`balance_transaction.frozen_until = order.paid_at + 7 天`、`frozen_resolved_at` 为空；卡密兑换返佣无退款路径，立即进入可用余额。
  - **可用/冻结展示**：`GET /account/balance` 返回 `balance` / `available_balance`（= 可用余额）、`frozen_balance`（冻结佣金）；`GET /distribution/commissions` 每行返回 `entry_type`（`commission` / `commission_refund`）、`order_no`、`buyer_name`、`frozen` / `frozen_until` / `frozen_resolved_at` / `clawed_back`。冻结佣金不可消费、不可提现（`BalanceService.debit` 只扣 `balance`），但不影响累计佣金 `total_commission`。
  - **佣金回退负数行展示**：`GET /distribution/commissions` 除 `amount_type='commission'` 外，还纳入 `amount_type='refund' AND source='order'` 且「同账号/同来源/同单据存在 `commission` 流水」的负数行（用户自己订单退款没有对应佣金流水，不会混入佣金列表）；回退行 `entry_type=commission_refund`、金额为负、`description="下级 {buyer_name} 退款，佣金回退"`（无名字时「下级退款，佣金回退」）、`buyer_name` 与 `order_no` 反查得到、`frozen=false`、`clawed_back=true`；同单据的原正向佣金行 `clawed_back=true`。
  - **到期解冻**：满 7 天且订单无 `manual_pending` 退款申请时自动由 `BalanceService.release_matured_frozen` 转入可用余额（打开钱包 `profile` / 提现申请 / 余额支付前都会触发，`profile` 时落库）；订单处于 `manual_pending`（窗口内已审过、待人工退款）时继续冻结，直到 `manual-complete`。
  - **退款回扣**：审核通过（含人工登记完成）时，若佣金仍在冻结态 → 直接扣 `frozen_balance`（`debit_frozen_commission`，`amount_type='refund'`）并写 `frozen_resolved_at`，**不动可用余额、不会扣成负数、不触发 refund_hold**；上级已入可用余额且恰好足够的旧/兜底佣金才会走可用余额扣款，不足仍置 `refund_hold` 交人工。
  - 部分退款（消耗后只退一部分）仍按原佣金**全额**回扣（不按退款比例折算；实测：100 元订单用 400 算力退 96 元，冻结佣金 20 元全额回扣）。
  - 余额充值（`balance`）、存储扩容包（`storage_addon`）订单不产生佣金，退款不触发回扣。
  - 如需部分退款按比例回扣，需另行明确口径；当前代码与实测定格在「全额回扣」。

## 四、备用开关

- `ENABLE_DISTRIBUTION`：分销总开关（默认关闭）。
- `ALLOW_MOCK_PAYMENT`：`POST /orders/:no/mock-paid` 联调用（生产默认关闭）。