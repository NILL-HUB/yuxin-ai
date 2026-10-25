import { type BasePaginatorResponse, type BaseResponse } from '@/shared/models/base'

export type BillingStatus = 'active' | 'disabled'
export type RedeemCodeStatus = '' | 'unused' | 'used' | 'disabled' | 'expired'
export type EntitlementValueType = 'string' | 'number' | 'decimal' | 'boolean' | 'json'

export type PlanEntitlement = {
  id?: string
  feature_key: string
  feature_value: string
  value_type: EntitlementValueType
  parsed_value?: unknown
}

export type PlanType = 'balance' | 'membership' | 'credits' | 'storage_addon'

export type Plan = {
  id: string
  code: string
  name: string
  description: string
  plan_type: PlanType
  duration_days: number
  grant_token_credits: number
  auto_renew_threshold_percent: number
  auto_renew_threshold_days: number
  purchase_limit: number
  purchase_limit_period: 'none' | 'all' | 'day' | 'week' | 'month'
  quota_refresh_period: 'none' | 'cycle'
  auto_renew_default?: boolean
  price: string
  status: BillingStatus
  sort_order: number
  created_at: number | null
  updated_at: number | null
  entitlements?: PlanEntitlement[]
}

export type PlanPayload = Partial<Omit<Plan, 'id' | 'created_at' | 'updated_at' | 'entitlements'>> & {
  entitlements?: PlanEntitlement[]
}

export type PlanListRequest = {
  keyword?: string
  status?: '' | BillingStatus
  current_page: number
  page_size: number
}

export type RedeemCodeBatch = {
  id: string
  name: string
  description?: string
  plan_id: string
  plan_name?: string | null
  quantity: number
  status?: string
  expires_at: number | null
  disabled_at?: number | null
  created_by: string | null
  created_at: number | null
}

export type RedeemCodeListRequest = {
  batch_id?: string
  status?: RedeemCodeStatus
  code_keyword?: string
  current_page: number
  page_size: number
}

export type RedeemCodeRecord = {
  id: string
  batch_id: string | null
  plan_id: string
  plan_name?: string | null
  code_mask: string
  status: RedeemCodeStatus
  redeemed_by: string | null
  redeemed_at: number | null
  expires_at: number | null
  disabled_at: number | null
  created_at: number | null
}

export type GenerateRedeemCodesRequest = {
  name: string
  description?: string
  plan_id: string
  quantity: number
  expires_at?: number
}

export type GeneratedRedeemCode = {
  plain_code: string
  code_mask: string
}

export type MembershipPlan = {
  id: string
  code: string
  name: string
  duration_days: number
  grant_token_credits: number
}

export type Membership = {
  id: string
  status: string
  /** 服务端生效判定（status=active 且未过期）：身份标识据此回落「免费用户」。 */
  is_active: boolean
  started_at: number | null
  expires_at: number | null
  source: string
  source_id: string | null
  plan: MembershipPlan | null
}

export type CreditAccount = {
  account_id: string
  balance: number
  total_granted: number
  total_consumed: number
}

export type CreditTransaction = {
  id: string
  amount: number
  balance_after?: number
  transaction_type: string
  source: string
  source_id: string | null
  description: string
  created_at: number | null
  ref_id?: string | null
  tx_count?: number | null
  task_message?: string | null
}

export type RecentTaskConsume = {
  id: string
  amount: number
  transaction_type: string
  source: string
  source_id: string | null
  message: string | null
  created_at: number | null
}

export type MembershipSummary = {
  membership: Membership | null
  credit_account: CreditAccount
  recent_transactions: CreditTransaction[]
  recent_tasks?: RecentTaskConsume[]
}

export type RedeemRecord = {
  id: string
  code_mask: string
  redeemed_at: number | null
  plan: MembershipPlan | null
  grant_token_credits: number
  membership_expires_at: number | null
}

export type RedeemRecordList = {
  list: RedeemRecord[]
}

export type PlanListResponse = BasePaginatorResponse<Plan>
export type PlanResponse = BaseResponse<Plan>
export type RedeemCodeBatchListResponse = BasePaginatorResponse<RedeemCodeBatch>
export type RedeemCodeListResponse = BasePaginatorResponse<RedeemCodeRecord>
export type GenerateRedeemCodesResponse = BaseResponse<{ batch: RedeemCodeBatch; codes: GeneratedRedeemCode[] }>
export type BillingConfig = {
  code: string
  value_numeric: number
  description?: string
}
export type BillingConfigPayload = {
  code?: string
  value_numeric: number
  description?: string
}
export type BillingConfigResponse = BaseResponse<BillingConfig>

export type PlainCodeResponse = BaseResponse<{ id: string; code_mask: string; plain_code: string }>
export type MembershipSummaryResponse = BaseResponse<MembershipSummary>
export type RedeemRecordListResponse = BaseResponse<RedeemRecordList>
export type CreditTransactionList = {
  list: CreditTransaction[]
  total: number
  total_consumed: number
  page: number
  page_size: number
}
export type CreditTransactionListResponse = BaseResponse<CreditTransactionList>
