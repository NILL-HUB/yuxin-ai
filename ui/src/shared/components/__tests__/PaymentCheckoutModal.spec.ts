/**
 * 支付收银台组件（2026-12-04 打通 Web 支付链路的收口点）。
 *
 * 守四件事：
 * 1. **任何形态都有二维码**：`native` 用 `code_url`，`page`/`h5` 用 `pay_url`
 *    渲染——手机上保存到相册或长按识别同样能付，不能因为「手机扫不了自己屏幕」
 *    就砍掉二维码（2026-12-04 修正的错误假设）。
 * 2. **有 `pay_url` 就给跳转按钮**；`native` 没有 URL，不能凭空给按钮。
 * 3. 支付后轮询 `/orders/{order_no}/sync`，paid 即 emit 并自动关窗。
 * 4. 轮询失败/超时给出可操作提示，而不是静默卡住。
 */
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  syncOrderStatus: vi.fn(),
  qrcode: vi.fn(),
}))

vi.mock('@/shared/services/commerce', () => ({
  syncOrderStatus: mocks.syncOrderStatus,
}))

vi.mock('@/shared/utils/qrcode', () => ({
  getDistributionQrcodeDataUrl: mocks.qrcode,
}))

import PaymentCheckoutModal from '../PaymentCheckoutModal.vue'

const stubs = {
  AppModal: {
    props: ['visible', 'title'],
    template: '<div v-if="visible" class="modal-stub"><slot /></div>',
  },
  AppButton: {
    props: ['variant', 'size', 'loading'],
    template: '<button class="btn-stub" @click="$emit(\'click\')"><slot /></button>',
  },
}

const mountModal = (payment: Record<string, unknown> | null, orderNo = 'PO202601010001') =>
  mount(PaymentCheckoutModal, {
    props: { visible: true, payment: payment as never, orderNo },
    global: { stubs },
  })

beforeEach(() => {
  vi.clearAllMocks()
  mocks.qrcode.mockResolvedValue('data:image/png;base64,AAAA')
  mocks.syncOrderStatus.mockResolvedValue({ status: 'pending' })
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('PaymentCheckoutModal', () => {
  it('native 形态用 code_url 生成二维码，且没有跳转按钮（无 pay_url）', async () => {
    const wrapper = mountModal({
      provider: 'wechat',
      pay_type: 'native',
      code_url: 'weixin://wxpay/bizpayurl?pr=abc',
      out_trade_no: 'PO1',
      amount: 60,
    })
    await flushPromises()

    expect(mocks.qrcode).toHaveBeenCalledWith('weixin://wxpay/bizpayurl?pr=abc', 200)
    expect(wrapper.find('img').attributes('src')).toBe('data:image/png;base64,AAAA')
    // native 无 pay_url → 不能给跳转按钮（打开会空白）
    expect(wrapper.text()).not.toContain('打开支付页面')
  })

  it('page 形态同时给跳转按钮与二维码（pay_url 也能扫/长按/保存）', async () => {
    const wrapper = mountModal({
      provider: 'alipay',
      pay_type: 'page',
      pay_url: 'https://openapi.alipay.com/gateway.do?xxx',
      out_trade_no: 'PO1',
      amount: 60,
    })
    await flushPromises()

    // 关键：page 形态也必须有二维码，手机上保存到相册即可支付
    expect(mocks.qrcode).toHaveBeenCalledWith('https://openapi.alipay.com/gateway.do?xxx', 200)
    expect(wrapper.find('img').attributes('src')).toBe('data:image/png;base64,AAAA')
    expect(wrapper.text()).toContain('打开支付页面')
  })

  it('h5 形态同样给二维码与跳转按钮', async () => {
    const wrapper = mountModal({
      provider: 'wechat',
      pay_type: 'h5',
      pay_url: 'https://wx.tenpay.com/cgi-bin/mmpayweb-bin/checkmweb?prepay_id=1',
      out_trade_no: 'PO1',
      amount: 60,
    })
    await flushPromises()

    expect(mocks.qrcode).toHaveBeenCalledWith(
      'https://wx.tenpay.com/cgi-bin/mmpayweb-bin/checkmweb?prepay_id=1',
      200,
    )
    expect(wrapper.find('img').exists()).toBe(true)
    expect(wrapper.text()).toContain('打开支付页面')
  })

  it('同步到 paid 时 emit paid 并自动关窗（不再等用户点关闭）', async () => {
    mocks.syncOrderStatus.mockResolvedValue({ status: 'paid' })
    const wrapper = mountModal({
      provider: 'alipay',
      pay_type: 'page',
      pay_url: 'https://pay.example.com/x',
      out_trade_no: 'PO1',
      amount: 60,
    })
    await flushPromises()

    const paidBtn = wrapper.findAll('.btn-stub').find((b) => b.text().includes('我已完成支付'))
    expect(paidBtn).toBeTruthy()
    await paidBtn!.trigger('click')
    await flushPromises()

    expect(mocks.syncOrderStatus).toHaveBeenCalledWith('PO202601010001')
    expect(wrapper.emitted('paid')?.[0]).toEqual(['PO202601010001'])
    // 成功后「我已完成支付」消失，并在短暂延时后自动关闭
    expect(wrapper.findAll('.btn-stub').some((b) => b.text().includes('我已完成支付'))).toBe(false)
    vi.advanceTimersByTime(900)
    await flushPromises()
    expect(wrapper.emitted('update:visible')?.[0]).toEqual([false])
    expect(wrapper.emitted('cancelled')).toBeUndefined()
  })

  it('轮询保持 pending 时不 emit paid', async () => {
    const wrapper = mountModal({
      provider: 'alipay',
      pay_type: 'page',
      pay_url: 'https://pay.example.com/x',
      out_trade_no: 'PO1',
      amount: 60,
    })
    await flushPromises()

    const paidBtn = wrapper.findAll('.btn-stub').find((b) => b.text().includes('我已完成支付'))
    await paidBtn!.trigger('click')
    await flushPromises()

    expect(mocks.syncOrderStatus).toHaveBeenCalled()
    expect(wrapper.emitted('paid')).toBeUndefined()
  })

  it('完全没有支付参数时不渲染二维码也不跳转（降级为不可用提示）', async () => {
    const wrapper = mountModal({
      provider: 'alipay',
      pay_type: 'unknown',
      out_trade_no: 'PO1',
      amount: 60,
    })
    await flushPromises()

    expect(mocks.qrcode).not.toHaveBeenCalled()
    expect(wrapper.find('img').exists()).toBe(false)
    expect(wrapper.text()).toContain('暂不支持在线支付')
  })
})
