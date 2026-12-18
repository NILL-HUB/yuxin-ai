import { type BasePaginatorResponse, type BaseResponse } from '@/shared/models/base'

export type DistributionSuperior = {
  id: string
  name: string
}

export type MyDistribution = {
  referral_code: string
  share_url: string
  superior: DistributionSuperior | null
  subordinate_count: number
  high_rate_locked: boolean
  commission_rate: string
}

export type DistributionSubordinate = {
  id: string
  name: string
  email?: string | null
  bound_at: number | null
  source: string
}

export type DistributionCommission = {
  id: string
  /** commission=正常返佣；commission_refund=下级退款导致的佣金回退（负数） */
  entry_type?: 'commission' | 'commission_refund' | string
  account_id?: string
  account_name?: string | null
  buyer_name?: string | null
  order_no?: string | null
  amount: number
  rate: number | null
  source: string
  source_id: string | null
  description: string
  /** 佣金是否仍在冻结期（下级订单 7 天退款保障期内不可动用） */
  frozen?: boolean
  frozen_until?: number | null
  frozen_resolved_at?: number | null
  /** 因下级订单退款被全额回扣 */
  clawed_back?: boolean
  created_at: number | null
}

export type RegisterInviteInfo = {
  valid: boolean
  required: boolean
  inviter_name: string
}

export type MyDistributionResponse = BaseResponse<MyDistribution>
export type SubordinateListResponse = BasePaginatorResponse<DistributionSubordinate>
export type CommissionListResponse = BasePaginatorResponse<DistributionCommission>
export type RegisterInviteInfoResponse = BaseResponse<RegisterInviteInfo>