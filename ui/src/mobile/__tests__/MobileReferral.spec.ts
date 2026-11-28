import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import MobileReferral from '../MobileReferral.vue'

const mocks = vi.hoisted(() => ({
  getBalanceProfile: vi.fn(),
  createWithdrawal: vi.fn(),
  listWithdrawals: vi.fn(),
  getMyDistribution: vi.fn(),
  getDistributionQrcode: vi.fn(),
  listMyCommissions: vi.fn(),
  listSubordinates: vi.fn(),
}))

vi.mock('@/shared/services/balance', () => ({
  getBalanceProfile: mocks.getBalanceProfile,
  createWithdrawal: mocks.createWithdrawal,
  listWithdrawals: mocks.listWithdrawals,
}))

vi.mock('@/shared/services/distribution', () => ({
  getMyDistribution: mocks.getMyDistribution,
  getDistributionQrcode: mocks.getDistributionQrcode,
  listMyCommissions: mocks.listMyCommissions,
  listSubordinates: mocks.listSubordinates,
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn(), replace: vi.fn() }),
}))

const stubs = {
  'icon-refresh': { template: '<i />' },
  'icon-copy': { template: '<i />' },
}

const mountPage = async (qr?: { qrcode_url: string; share_url: string }) => {
  mocks.getBalanceProfile.mockResolvedValue({
    balance: 325.5,
    recharge_balance: 0,
    commission_balance: 325.5,
    total_withdrawn: 20,
    total_purchased: 0,
    high_rate_locked: false,
    quota_credit: 100,
    permanent_credit: 10,
  })
  mocks.getMyDistribution.mockResolvedValue({
    referral_code: 'NILL88',
    share_url: 'https://example.com/register?ref=NILL88',
    superior: null,
    subordinate_count: 3,
    high_rate_locked: false,
    commission_rate: '0.1',
  })
  mocks.getDistributionQrcode.mockResolvedValue(
    qr || { qrcode_url: '', share_url: '' },
  )
  mocks.listWithdrawals.mockResolvedValue({ list: [] })
  mocks.listSubordinates.mockResolvedValue({
    list: [{ id: 's1', name: '小明', email: null, bound_at: 1790000000, source: 'link' }],
  })
  mocks.listMyCommissions.mockResolvedValue({
    list: [
      {
        id: 'c1',
        buyer_name: '小明',
        account_name: null,
        amount: 12.5,
        rate: 0.1,
        source: 'order',
        source_id: null,
        description: '订单返佣',
        created_at: 1790000000,
      },
    ],
  })
  mocks.createWithdrawal.mockResolvedValue({})

  const wrapper = mount(MobileReferral, { global: { stubs } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('MobileReferral', () => {
  it('renders commission, invite code and referral data', async () => {
    const wrapper = await mountPage()
    const text = wrapper.text()
    expect(text).toContain('325.50')
    expect(text).toContain('NILL88')
    expect(text).toContain('3')
    expect(text).toContain('小明')
    expect(text).toContain('12.50')
  })

  it('submits a withdrawal request', async () => {
    const wrapper = await mountPage()
    await wrapper.find('.mm-input').setValue('10')
    await wrapper.find('.mr-withdraw .m2-btn').trigger('click')
    await flushPromises()
    expect(mocks.createWithdrawal).toHaveBeenCalledWith(10)
  })

  it('blocks withdrawals above the commission balance', async () => {
    const wrapper = await mountPage()
    await wrapper.find('.mm-input').setValue('999')
    const button = wrapper.find('.mr-withdraw .m2-btn')
    expect(button.attributes('disabled')).toBeDefined()
  })

  it('renders the scan-to-register QR block with a disabled save button when QR missing', async () => {
    const wrapper = await mountPage()
    // 二维码不可用时展示降级文案，保存按钮禁用（不误导用户）
    expect(wrapper.text()).toContain('二维码暂不可用')
    const save = wrapper.find('[data-test="referral-save-qr"]')
    expect(save.exists()).toBe(true)
    expect(save.attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="referral-qrcode"]').exists()).toBe(false)
  })

  it('renders the QR image when available', async () => {
    // 注意：mountPage 内部会设置 mock，覆盖必须在调用时传入（否则被覆盖）
    const wrapper = await mountPage({ qrcode_url: 'blob:qr-demo', share_url: '' })
    const img = wrapper.find('[data-test="referral-qrcode"]')
    expect(img.exists()).toBe(true)
    expect(img.attributes('src')).toBe('blob:qr-demo')
    expect(wrapper.find('[data-test="referral-save-qr"]').attributes('disabled')).toBeUndefined()
  })
})
