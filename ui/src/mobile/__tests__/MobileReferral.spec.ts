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

const arcoMocks = vi.hoisted(() => ({
  confirm: vi.fn((options: { onOk?: () => void }) => {
    options?.onOk?.()
  }),
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
  Modal: { confirm: arcoMocks.confirm },
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn(), replace: vi.fn() }),
}))

// 二维码在前端生成（qrcode 为 CJS 包，组件用动态 import）；测试里替换为固定 dataURL
vi.mock('qrcode', () => ({
  default: { toDataURL: vi.fn(async () => 'data:image/png;base64,QR-DEMO') },
}))

const stubs = {
  'icon-refresh': { template: '<i />' },
  'icon-copy': { template: '<i />' },
}

const mountPage = async (opts?: { shareUrl?: string }) => {
  mocks.getBalanceProfile.mockResolvedValue({
    balance: 325.5,
    frozen_balance: 12.34,
    available_balance: 325.5,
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
    share_url:
      opts?.shareUrl === undefined
        ? 'https://example.com/register?ref=NILL88'
        : opts.shareUrl,
    superior: null,
    subordinate_count: 3,
    high_rate_locked: false,
    commission_rate: '0.1',
  })
  mocks.getDistributionQrcode.mockResolvedValue({ qrcode_url: '', share_url: '' })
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
        frozen: true,
        frozen_until: 1790000000,
        frozen_resolved_at: null,
        clawed_back: false,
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
    expect(text).toContain('冻结金额')
    expect(text).toContain('12.34')
    expect(text).toContain('7 天退款保障期')
    expect(text).toContain('NILL88')
    expect(text).toContain('3')
    expect(text).toContain('小明')
    expect(text).toContain('12.50')
    expect(text).toContain('冻结中')
  })

  it('submits a withdrawal request with payout info', async () => {
    const wrapper = await mountPage()
    const inputs = wrapper.findAll('.mr-withdraw .mm-input')
    await inputs[0].setValue('10')
    await inputs[1].setValue('张三')
    await inputs[2].setValue('13800138000')
    await inputs[3].setValue('中国工商银行北京分行')
    await inputs[4].setValue('62220212345678903')
    await wrapper.find('.mr-withdraw .ios-btn').trigger('click')
    await flushPromises()
    expect(mocks.createWithdrawal).toHaveBeenCalledWith(10, {
      account_name: '张三',
      bank_card_no: '62220212345678903',
      bank_name: '中国工商银行北京分行',
      phone: '13800138000',
    })
  })

  it('blocks withdrawals above the available balance', async () => {
    const wrapper = await mountPage()
    await wrapper.find('.mm-input').setValue('999')
    const button = wrapper.find('.mr-withdraw .ios-btn')
    expect(button.attributes('disabled')).toBeDefined()
  })

  it('renders the scan-to-register QR block with a disabled save button when share url missing', async () => {
    const wrapper = await mountPage({ shareUrl: '' })
    // 分享链接缺失时无法生成二维码：展示降级文案，保存按钮禁用（不误导用户）
    expect(wrapper.text()).toContain('二维码暂不可用')
    const save = wrapper.find('[data-test="referral-save-qr"]')
    expect(save.exists()).toBe(true)
    expect(save.attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="referral-qrcode"]').exists()).toBe(false)
  })

  it('renders the QR image generated from the share url', async () => {
    const wrapper = await mountPage()
    await flushPromises()
    const img = wrapper.find('[data-test="referral-qrcode"]')
    expect(img.exists()).toBe(true)
    expect(img.attributes('src')).toBe('data:image/png;base64,QR-DEMO')
    expect(wrapper.find('[data-test="referral-save-qr"]').attributes('disabled')).toBeUndefined()
  })
})
