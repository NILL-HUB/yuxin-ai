import { get, post } from '@/shared/utils/request'
import {
  type AdminOrderListResponse,
  type AdminOrderResponse,
  type RefundListResponse,
  type WithdrawalListResponse,
  type WithdrawalResponse,
} from '@/shared/models/commerce'

export const listAdminOrders = async (params: {
  status?: string
  order_source?: string
  account_id?: string
  current_page: number
  page_size: number
}) => {
  const response = await get<AdminOrderListResponse>('/admin/orders', { params })
  return response.data
}

export const getAdminOrderDetail = async (orderId: string) => {
  const response = await get<AdminOrderResponse>(`/admin/orders/${orderId}`)
  return response.data
}

export const closeAdminOrder = async (orderId: string) => {
  const response = await post<AdminOrderResponse>(`/admin/orders/${orderId}/close`)
  return response.data
}

export const listAdminWithdrawals = async (params: { status?: string; current_page: number; page_size: number }) => {
  const response = await get<WithdrawalListResponse>('/admin/withdrawals', { params })
  return response.data
}

export const reviewWithdrawal = async (
  withdrawId: string,
  action: 'approve' | 'reject',
  note: string,
  payoutNote = '',
) => {
  const response = await post<WithdrawalResponse>(`/admin/withdrawals/${withdrawId}/${action}`, {
    body: { note, payout_note: payoutNote },
  })
  return response.data
}

export const listAdminRefunds = async (params: { status?: string; current_page: number; page_size: number }) => {
  const response = await get<RefundListResponse>('/admin/refunds', { params })
  return response.data
}

export type AdminRefundReviewAction = 'approve' | 'reject' | 'manual-complete'
export type AdminRefundReviewResult = {
  id: string
  status: string
  refund_amount: number
  deducted_amount: number
  consumed_credits: number
  refund_channel: string
  refund_no: string
  channel_status: string
  channel_message: string
}

export const reviewRefund = async (refundId: string, action: AdminRefundReviewAction, note: string) => {
  const response = await post<{ code: string; message: string; data: AdminRefundReviewResult }>(
    `/admin/refunds/${refundId}/${action}`,
    { body: { note } },
  )
  return response.data
}