import { get, post } from '@/shared/utils/request'
import {
  type BalanceProfileResponse,
  type WithdrawalListResponse,
  type WithdrawalResponse,
} from '@/shared/models/commerce'

export type WithdrawalPayoutInfo = {
  account_name: string
  bank_card_no: string
  bank_name: string
  phone: string
}

export const getBalanceProfile = async () => {
  const response = await get<BalanceProfileResponse>('/account/balance')
  return response.data
}

export const createWithdrawal = async (amount: number, payout: WithdrawalPayoutInfo) => {
  const response = await post<WithdrawalResponse>('/balance/withdraw', {
    body: {
      amount: String(amount),
      account_name: payout.account_name,
      bank_card_no: payout.bank_card_no,
      bank_name: payout.bank_name,
      phone: payout.phone,
    },
  })
  return response.data
}

export const listWithdrawals = async (params: { current_page: number; page_size: number }) => {
  const response = await get<WithdrawalListResponse>('/balance/withdrawals', { params })
  return response.data
}

export const cancelWithdrawal = async (withdrawId: string) => {
  const response = await post<WithdrawalResponse>(`/balance/withdrawals/${withdrawId}/cancel`)
  return response.data
}
