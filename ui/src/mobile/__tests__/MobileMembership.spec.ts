import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import MobileMembership from '../MobileMembership.vue'

const mocks = vi.hoisted(() => ({
  getMembershipSummary: vi.fn(),
  getCreditTransactions: vi.fn(),
  redeemCode: vi.fn(),
  getBalanceProfile: vi.fn(),
  createOrder: vi.fn(),
  createRefund: vi.fn(),
  getRefundPreview: vi.fn(),
  listOrders: vi.fn(),
  listPaymentMethods: vi.fn(),
  listPlans: vi.fn(),
  listRefunds: vi.fn(),
}))

vi.mock('@/shared/services/billing', () => ({
  getMembershipSummary: mocks.getMembershipSummary,
  getCreditTransactions: mocks.getCreditTransactions,
  redeemCode: mocks.redeemCode,
}))

vi.mock('@/shared/services/balance', () => ({
  getBalanceProfile: mocks.getBalanceProfile,
}))

vi.mock('@/shared/services/commerce', () => ({
  createOrder: mocks.createOrder,
  createRefund: mocks.createRefund,
  getRefundPreview: mocks.getRefundPreview,
  listOrders: mocks.listOrders,
  listPaymentMethods: mocks.listPaymentMethods,
  listPlans: mocks.listPlans,
  listRefunds: mocks.listRefunds,
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn(), replace: vi.fn() }),
}))

const stubs = {
  'icon-refresh': { template: '<i />' },
}

const plan = (overrides: Record<string, unknown>) => ({
  id: 'p1',
  code: 'monthly',
  name: '月卡',
  description: '',
  plan_type: 'membership',
  duration_days: 30,
  grant_token_credits: 1000,
  price: '29.00',
  status: 'active',
  sort_order: 1,
  auto_renew_threshold_percent: null,
  auto_renew_threshold_days: null,
  purchase_limit: 0,
  purchase_limit_period: 'none',
  quota_refresh_period: 'none',
  ...overrides,
})

const mountPage = async (profileBalance = 0) => {
  mocks.getMembershipSummary.mockResolvedValue({
    membership: {
      id: 'm1',
      status: 'active',
      is_active: true,
      started_at: null,
      expires_at: 1790000000,
      source: 'order',
      source_id: null,
      plan: { name: '标准会员' },
    },
    credit_account: { account_id: 'a1', balance: 1280, total_granted: 5000, total_consumed: 3720 },
    recent_transactions: [],
  })
  mocks.getBalanceProfile.mockResolvedValue({
    balance: profileBalance,
    frozen_balance: 8.8,
    available_balance: profileBalance,
    recharge_balance: 0,
    commission_balance: 0,
    total_withdrawn: 0,
    total_purchased: 0,
    high_rate_locked: false,
    quota_credit: 1280,
    permanent_credit: 200,
  })
  mocks.listPlans.mockResolvedValue({
    list: [
      plan({}),
      plan({ id: 'p2', code: 'yearly', name: '年卡', duration_days: 365, price: '299.00' }),
      plan({ id: 't1', code: 'topup', name: '算力包', plan_type: 'balance', price: '10.00' }),
    ],
  })
  mocks.listPaymentMethods.mockResolvedValue({
    list: [
      { provider: 'alipay', name: '支付宝', online: true },
      { provider: 'wechat', name: '微信', online: true },
    ],
  })
  mocks.listOrders.mockResolvedValue({ list: [] })
  mocks.listRefunds.mockResolvedValue({ list: [] })
  mocks.getRefundPreview.mockResolvedValue({
    order_no: 'o1',
    order_amount: 29,
    plan_type: 'membership',
    pay_method: 'balance',
    grant_credits: 1000,
    consumed_credits: 0,
    credits_per_yuan: 100,
    deducted_amount: 0,
    refund_amount: 29,
    refundable: true,
  })
  mocks.createRefund.mockResolvedValue({ id: 'r1', order_no: 'o1', status: 'pending' })
  mocks.getCreditTransactions.mockResolvedValue({
    list: [
      {
        id: 'tx1',
        amount: -12,
        balance_after: 1280,
        transaction_type: 'consume',
        source: 'agent',
        source_id: null,
        description: '对话消耗',
        created_at: 1790000000,
      },
    ],
    total: 1,
    total_consumed: 12,
    page: 1,
    page_size: 10,
  })
  mocks.createOrder.mockResolvedValue({ order: { order_no: 'o1' }, payment_params: null })
  mocks.redeemCode.mockResolvedValue({})

  const wrapper = mount(MobileMembership, { global: { stubs } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('MobileMembership', () => {
  it('renders membership status, credits and plans', async () => {
    const wrapper = await mountPage()
    const text = wrapper.text()
    expect(text).toContain('标准会员')
    expect(text).toContain('1,280')
    expect(text).toContain('会员套餐')
    expect(text).toContain('月卡')
    expect(text).toContain('¥29.00')
    expect(text).toContain('算力充值')
    expect(text).toContain('算力包')
    expect(text).toContain('算力流水')
    expect(text).toContain('对话消耗')
    expect(text).toContain('可用余额')
    expect(text).toContain('冻结金额')
    expect(text).toContain('8.80')
    expect(text).toContain('7 天退款保障期')
  })

  it('disables balance purchase when the balance is too low', async () => {
    const wrapper = await mountPage()
    const buyButton = wrapper.find('.mm-buy .ios-btn')
    expect(buyButton.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('不足以支付')
  })

  it('creates an order with the selected plan and payment method', async () => {
    const wrapper = await mountPage(100)

    await wrapper.find('.mm-buy .ios-btn').trigger('click')
    await flushPromises()

    expect(mocks.createOrder).toHaveBeenCalledWith('p1', 'balance')
  })

  it('redeems a code', async () => {
    const wrapper = await mountPage()
    const input = wrapper.find('.mm-input')
    await input.setValue('CODE-123')
    await wrapper.find('.mm-redeem .ios-btn').trigger('click')
    await flushPromises()

    expect(mocks.redeemCode).toHaveBeenCalledWith('CODE-123')
  })
})
