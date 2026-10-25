import { get, post } from '@/shared/utils/request'
import {
  type CreditTransactionListResponse,
  type MembershipSummaryResponse,
  type RedeemRecordListResponse,
} from '@/shared/models/billing'

export const redeemCode = (code: string) => {
  return post('/redeem-codes/redeem', { body: { code } })
}

export const getMembershipSummary = async () => {
  const response = await get<MembershipSummaryResponse>('/membership/summary')
  return response.data
}

export const getCreditTransactions = async (params?: {
  page?: number
  page_size?: number
}) => {
  const response = await get<CreditTransactionListResponse>('/membership/credit-transactions', {
    params,
  })
  return response.data
}

export const getRedeemRecords = async () => {
  const response = await get<RedeemRecordListResponse>('/membership/redeem-records')
  return response.data
}
