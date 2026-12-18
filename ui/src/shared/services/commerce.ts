import { get, post } from '@/shared/utils/request'
import {
  type AutoRenewalActionResponse,
  type AutoRenewalListResponse,
  type OrderCreateResponse,
  type OrderListResponse,
  type OrderResponse,
  type PaymentMethodListResponse,
  type PlanListResponse,
  type RefundCreateResponse,
  type RefundListResponse,
  type RefundPreviewResponse,
} from '@/shared/models/commerce'

export const listPlans = async (params: { current_page: number; page_size: number; status?: string }) => {
  const response = await get<PlanListResponse>('/plans', { params })
  return response.data
}

/**
 * 客户端形态：决定支付形态（后端据此选支付宝 page/wap、微信 native/h5）。
 *
 * 为什么不靠后端按 UA 猜：App 内用系统浏览器打开时 UA 可能被改写，
 * 而前端**明确知道自己跑在什么容器里**。显式传更可靠，后端只在缺省时按 UA 兜底。
 */
export const resolveClientChannel = (): 'web' | 'h5' => {
  if (typeof window === 'undefined') return 'web'
  // Capacitor / 移动浏览器：用 H5 形态（可唤起微信/支付宝 App）
  const isCapacitor = Boolean(
    (window as unknown as { Capacitor?: { isNativePlatform?: () => boolean } }).Capacitor
      ?.isNativePlatform?.(),
  )
  const isMobileUa = /android|iphone|ipad|ipod|mobile/i.test(navigator.userAgent || '')
  return isCapacitor || isMobileUa ? 'h5' : 'web'
}

export const createOrder = async (planId: string, payMethod: string) => {
  const response = await post<OrderCreateResponse>('/orders', {
    body: {
      plan_id: planId,
      pay_method: payMethod,
      client_channel: resolveClientChannel(),
    },
  })
  return response.data
}

/**
 * 主动查单同步（支付回调丢失时的兜底）。
 *
 * 用户在支付页完成后回到应用，前端轮询本接口；以渠道侧「已支付」为准补确认。
 * 后端 `confirm_paid` 幂等，重复调用不会重复发放权益。
 */
export const syncOrderStatus = async (orderNo: string) => {
  const response = await post<OrderResponse>(`/orders/${encodeURIComponent(orderNo)}/sync`)
  return response.data
}

export const listPaymentMethods = async () => {
  const response = await get<PaymentMethodListResponse>('/payment-methods')
  return response.data
}

export const listOrders = async (params: { current_page: number; page_size: number }) => {
  const response = await get<OrderListResponse>('/orders', { params })
  return response.data
}

export const getOrderDetail = async (orderNo: string) => {
  const response = await get<OrderResponse>(`/orders/${orderNo}`)
  return response.data
}

export const cancelOrder = async (orderNo: string) => {
  const response = await post<OrderResponse>(`/orders/${orderNo}/cancel`)
  return response.data
}

export const mockPaidOrder = async (orderNo: string) => {
  const response = await post<OrderResponse>(`/orders/${orderNo}/mock-paid`)
  return response.data
}

export const getRefundPreview = async (orderNo: string) => {
  const response = await get<RefundPreviewResponse>('/refunds/preview', { params: { order_no: orderNo } })
  return response.data
}

export const createRefund = async (orderNo: string, reason: string) => {
  const response = await post<RefundCreateResponse>('/refunds', { body: { order_no: orderNo, reason } })
  return response.data
}

export const listRefunds = async (params: { current_page: number; page_size: number }) => {
  const response = await get<RefundListResponse>('/refunds', { params })
  return response.data
}

export const listAutoRenewals = async () => {
  const response = await get<AutoRenewalListResponse>('/auto-renewals')
  return response.data
}

export const createAutoRenewal = async (planId: string, payMethod: string) => {
  const response = await post<AutoRenewalActionResponse>('/auto-renewals', { body: { plan_id: planId, pay_method: payMethod } })
  return response.data
}

export const setAutoRenewalStatus = async (renewalId: string, action: 'pause' | 'resume' | 'cancel') => {
  const response = await post<AutoRenewalActionResponse>(`/auto-renewals/${renewalId}/${action}`)
  return response.data
}