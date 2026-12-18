import { type BasePaginatorResponse, type BaseResponse } from '@/shared/models/base'
import { type PlanType } from '@/shared/models/billing'

// PlanType 的唯一事实源在 @/shared/models/billing（含 storage_addon）；
// 此处不再本地定义，避免同一概念两处取值分叉。

export type BalanceProfile = {
  /** 可用余额（可消费/可提现；不含冻结佣金） */
  balance: number
  /** 可用余额（与 balance 同值，显式字段便于展示） */
  available_balance?: number
  /** 冻结佣金：下级订单 7 天退款保障期内冻结，不可消费/提现 */
  frozen_balance?: number
  recharge_balance: number
  commission_balance: number
  total_withdrawn: number
  total_purchased: number
  high_rate_locked: boolean
  quota_credit: number
  permanent_credit: number
}

export type PurchaseOrder = {
  order_no: string
  plan_id: string
  plan_type: string
  amount: number
  pay_method: string
  order_source: string
  status: string
  transaction_id: string | null
  paid_at: number | null
  refund_at?: number | null
  /** 退款截止时间（支付时间 + 7 天，秒级时间戳） */
  refund_deadline?: number | null
  created_at: number | null
}

export type AdminPurchaseOrder = PurchaseOrder & {
  id: string
  account_id: string
  user_name?: string | null
  user_email?: string | null
}

/**
 * 在线支付参数（后端 `create_payment` 的返回，按渠道形态不同字段不同）。
 *
 * - `pay_type='page'|'h5'`：有 `pay_url`，前端跳转 / App 用系统浏览器打开
 * - `pay_type='native'`：有 `code_url`（二维码内容），前端渲染二维码让用户扫
 *
 * 前端**必须按 `pay_type` 分支**，不能假设一定有 `pay_url`——把 native 的
 * 二维码内容当成 URL 跳转会打开一个空白页。
 */
export type PaymentParams = {
  provider: string
  pay_type: 'page' | 'h5' | 'native' | string
  /** 跳转支付地址（page / h5 形态） */
  pay_url?: string
  /** 二维码内容（native 形态，需前端渲染成二维码图片） */
  code_url?: string
  out_trade_no: string
  amount: number
}

export type OrderCreateResult = {
  order: PurchaseOrder
  payment_params: PaymentParams | null
}

export type RefundRecord = {
  id: string
  account_id?: string | null
  user_name?: string | null
  user_email?: string | null
  order_no: string
  plan_type: string
  pay_method?: string
  order_status?: string
  amount: number
  order_amount?: number
  reason: string
  status: string
  review_note: string
  consumed_credits?: number
  deducted_amount?: number
  refund_amount?: number
  refund_channel?: string
  refund_no?: string
  channel_status?: string
  channel_message?: string
  created_at: number | null
}

export type RefundPreview = {
  order_no: string
  order_amount: number
  plan_type: string
  pay_method: string
  grant_credits: number
  consumed_credits: number
  credits_per_yuan: number
  deducted_amount: number
  refund_amount: number
  refundable: boolean
  /** 不可退原因：refund_window_expired（超过 7 天）/ consumption_exceeded（消耗超过可退金额） */
  not_refundable_reason?: string | null
  /** 退款截止时间（支付时间 + 7 天，秒级时间戳） */
  refund_deadline?: number | null
}

export type WithdrawalRecord = {
  id: string
  account_id: string
  user_name?: string | null
  user_email?: string | null
  amount: number
  status: string
  review_note: string
  payout_note?: string
  account_name?: string
  bank_name?: string
  bank_card_masked?: string
  phone_masked?: string
  /** 仅管理端审核视图返回完整收款信息 */
  bank_card_no?: string
  phone?: string
  created_at: number | null
}

export type AutoRenewal = {
  id: string
  plan_id: string
  plan_name: string
  plan_type: string
  pay_method: string
  status: string
  trigger: string
  threshold_percent: number | null
  threshold_days: number | null
  next_renew_at: number | null
  last_renewed_at: number | null
  renew_count: number
  fail_count: number
}

export type CommercePlan = {
  id: string
  code: string
  name: string
  description: string
  plan_type: PlanType
  duration_days: number
  grant_token_credits: number
  /** 存储扩容容量（GB），仅 storage_addon 套餐有意义 */
  storage_quota_gb?: number
  price: string
  status: string
  sort_order: number
  auto_renew_threshold_percent: number | null
  auto_renew_threshold_days: number | null
  purchase_limit: number
  purchase_limit_period: 'none' | 'all' | 'day' | 'week' | 'month'
  quota_refresh_period: 'none' | 'cycle'
  auto_renew_default?: boolean
}

export type OrderListResponse = BasePaginatorResponse<PurchaseOrder>
export type OrderCreateResponse = BaseResponse<OrderCreateResult>
export type OrderResponse = BaseResponse<PurchaseOrder>
export type PaymentMethod = {
  provider: string
  name: string
  online: boolean
}
export type PaymentMethodListData = { list: PaymentMethod[] }
export type PaymentMethodListResponse = BaseResponse<PaymentMethodListData>
export type AdminOrderListResponse = BasePaginatorResponse<AdminPurchaseOrder>
export type AdminOrderResponse = BaseResponse<AdminPurchaseOrder>
export type RefundPreviewResponse = BaseResponse<RefundPreview>
export type RefundListResponse = BasePaginatorResponse<RefundRecord>
export type RefundCreateResponse = BaseResponse<{
  id: string
  order_no: string
  status: string
  refund_amount?: number
  deducted_amount?: number
  consumed_credits?: number
}>
export type WithdrawalListResponse = BasePaginatorResponse<WithdrawalRecord>
export type WithdrawalResponse = BaseResponse<{
  id: string
  account_id: string
  amount: number
  status: string
  review_note: string
  payout_note?: string
  account_name?: string
  bank_name?: string
  bank_card_masked?: string
  phone_masked?: string
  created_at: number | null
}>
export type AutoRenewalListData = { list: AutoRenewal[] }
export type AutoRenewalListResponse = BaseResponse<AutoRenewalListData>
export type AutoRenewalActionResponse = BaseResponse<{ id: string; status: string }>
export type BalanceProfileResponse = BaseResponse<BalanceProfile>
export type PlanListResponse = BasePaginatorResponse<CommercePlan>