# 提现收款信息、退款折算与存储扩容包完善（2026-12-19）

## 目标

1. **提现**：用户申请提现必须填写收款信息（持卡人姓名、手机号、开户行、银行卡号），提交后进入 admin 审核，审核通过后由管理员线下手动打款并登记打款备注。
2. **退款**：
   - 默认原付款账户返还：余额支付退回余额；微信/支付宝支付自动调用渠道退款接口原路退回，失败/渠道未配置转人工待处理，管理员人工退款后登记完成。
   - 购买套餐后若已消耗权益：按当前汇率锚定折算扣除。
     - 汇率：`billing_config.code = 'credits_per_yuan'`（默认 100，即 1 元 = 100 算力）。
     - 已消耗算力：该订单授予权益的消耗（订单支付后账户 `consume` 流水绝对值合计，封顶该订单授予算力 `grant_token_credits`）。
     - 扣除金额 = `max(0.10 元, ceil(已消耗算力 / credits_per_yuan, 2 位小数))`，哪怕只消耗 1 算力也至少扣 0.10 元。
     - 退款金额 = `max(0, 订单金额 - 扣除金额)`；扣除金额 ≥ 订单金额时不可退。
   - 权益回收按剩余未消耗部分回收（已消耗部分已折算扣款，不再重复收回）。
3. **存储容量扩容包**：复用已有 `plan_type='storage_addon'`（`storage_quota_gb` 权益，已计入知识库 / 文件中心 / 回收站占用），补齐：
   - 用户端（网页 + 移动端 + 桌面客户端）展示与购买；
   - 管理端套餐页 `storage_addon` 容量 GB 字段；
   - 退款回收校验（已用容量超过退款后配额时拒绝退款）；
   - 默认套餐种子（迁移插入，管理员可改价/改容量）。

## 关键口径与状态机

### 提现状态
- `pending`（待审核，金额已从余额挂起）
- `approved`（审核通过 = 管理员线下已打款，记录 `payout_note`）
- `rejected`（驳回，金额退回余额）
- `cancelled`（用户取消，金额退回余额）

### 退款状态
- `pending`（用户已提交，待审核）
- `approved`（退款完成：余额回补 / 渠道退款成功 / 人工登记已退）
- `rejected`（驳回）
- `manual_pending`（审核通过但渠道自动退款失败或未配置，待管理员人工退款并登记）

审核通过执行路径：
| 订单支付方式 | 退款去向 | 失败处理 |
|---|---|---|
| `balance`（余额购买 membership/credits/storage_addon） | 退回余额 | — |
| `wechat` / `alipay` 直购 | 调渠道退款接口（部分退款） | 转 `manual_pending` |
| `plan_type='balance'`（在线充值到余额） | 先从余额扣回充值金额，再调渠道退回 | 余额不足拒绝；渠道失败转 `manual_pending` |
| 其它 | 转 `manual_pending` | 管理员人工登记 |

## 改动清单

### 后端
- 模型：`WithdrawalRequest` 增加 `account_name / bank_card_no / bank_name / phone / payout_note`；`ReturnRequest` 增加 `refund_amount / deducted_amount / consumed_credits / refund_channel / refund_no / channel_status / channel_message`。
- 迁移：新增一个迁移（head `d2f3a4b5c6d7` 之后），加列 + `storage_addon` 默认套餐种子。
- `refund_policy.py`：退款折算单一权威（`compute_refund_quote` / `read_credits_per_yuan`）。
- `WithdrawalService`：收款信息强校验（单一入口）、用户端脱敏序列化、admin 完整序列化、approve 写 `payout_note`。
- `RefundService`：preview、申请（折算校验）、审核（渠道退款/余额回补/转人工）、`manual_complete`、权益剩余回收、storage_addon 容量校验。
- 支付适配器：`protocol.py` 增加 `refund()` 及 `PaymentRefundError`；微信、支付宝实现退款接口。
- 路由：`/balance/withdraw` 接收收款信息；`GET /refunds/preview`；`/admin/withdrawals/<id>/<action>` 接收 `payout_note`；`/admin/refunds/<id>/<action>` 支持 `manual-complete`；`/plans` 返回 `storage_quota_gb`。
- Schema：`WithdrawResp`、`RefundResp`、`OrderResp` 补字段。
- 支付描述：`storage_addon` → 「存储扩容包购买」。

### 管理端
- `AdminWithdrawalsView.vue`：展示完整收款信息、打款备注、确认打款二次确认。
- `AdminRefundsView.vue`：展示订单金额/已消耗算力/折算扣除/退款金额/渠道状态，支持人工已退登记。
- `PlanManageView.vue`：`storage_addon` 扩容容量 GB 输入（自动写 `storage_quota_gb` 权益）。

### 用户端
- 网页 `MembershipView.vue`：提现表单补收款信息 + 二次确认；订单退款显示预计退款金额/扣除明细；存储扩容包专区购买。
- 移动端 `MobileMembership.vue`：补提现、退款申请/记录、存储扩容包入口。
- 桌面客户端复用网页端。

### 测试与契约
- 后端单测（提现校验/脱敏/审核、退款折算/渠道退款/转人工/人工登记、扩容包退款校验、支付适配器退款）。
- 前端单测（MembershipView / MobileMembership / AdminWithdrawals / AdminRefunds / PlanManageView）+ i18n parity。
- `python api/scripts/api_contract.py generate` + `check`。
- 架构文档同步（`docs/prd/knowledge-base-product-form-design.md` 等）与 graphify 更新。

## 验收标准

1. 提现缺任一收款字段被拒；卡号/手机号格式错误被拒；审核页可见完整信息并可登记打款备注。
2. 99 元套餐（9900 算力）用 1 算力 → 扣 0.10 元，退 98.90 元；用 500 算力、汇率 100 → 扣 5.00 元，退 94.00 元；未消耗 → 全额退。
3. 微信/支付宝订单审核通过调用渠道退款成功后订单 `refunded`；渠道未配置/失败 → `manual_pending`，管理员登记人工已退后完成回收与状态落库。
4. 存储扩容包购买后容量立即计入配额；退款回收后配额减少；已用超过退款后配额时拒绝退款。
