import { defineComponent } from 'vue'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  summary: vi.fn(),
  currentUser: vi.fn(),
}))

vi.mock('@/shared/services/billing', () => ({ getMembershipSummary: mocks.summary }))
vi.mock('@/shared/services/account', () => ({ getCurrentUser: mocks.currentUser }))

import { useWidgetProfile } from '@/widget/use-widget-profile'
import { useAccountStore } from '@/shared/stores/account'

const summaryWith = (overrides: Record<string, unknown> = {}) => ({
  membership: null,
  credit_account: { account_id: 'u1', balance: 0, total_granted: 0, total_consumed: 0 },
  recent_transactions: [],
  ...overrides,
})

const activeMembership = {
  membership: { id: 'm1', status: 'active', is_active: true, plan: { id: 'p1', name: '专业版' } },
  credit_account: { account_id: 'u1', balance: 12345, total_granted: 0, total_consumed: 0 },
}

const setup = (loggedIn = true) => {
  const pinia = createPinia()
  setActivePinia(pinia)
  const i18n = createI18n({
    legacy: false,
    locale: 'zh-CN',
    messages: {
      'zh-CN': { widget: { profile: { guest: '未登录', freeUser: '免费用户', credits: '算力剩余' } } },
      'en-US': { widget: { profile: { guest: 'Not signed in', freeUser: 'Free plan', credits: 'Credits left' } } },
    },
  })
  let api!: ReturnType<typeof useWidgetProfile>
  mount(
    defineComponent({
      setup() {
        api = useWidgetProfile(() => loggedIn)
        return () => null
      },
    }),
    { global: { plugins: [pinia, i18n] } },
  )
  return api
}

describe('useWidgetProfile', () => {
  beforeEach(() => {
    localStorage.clear()
    localStorage.setItem('account', JSON.stringify({ id: 'u1', name: '林小满' }))
    mocks.summary.mockReset()
    mocks.currentUser.mockReset()
    mocks.summary.mockResolvedValue(summaryWith())
  })

  it('会员生效时显示套餐名与千分位余额', async () => {
    mocks.summary.mockResolvedValue(summaryWith(activeMembership))
    const api = setup()

    await api.loadProfile()

    expect(api.membershipLabel.value).toBe('专业版')
    expect(api.creditsValue.value).toBe('12,345')
    expect(api.displayName.value).toBe('林小满')
  })

  it('无生效会员回落「免费用户」，余额 0 显示 0 而不是占位符', async () => {
    const api = setup()

    await api.loadProfile()

    expect(api.membershipLabel.value).toBe('免费用户')
    expect(api.creditsValue.value).toBe('0')
  })

  it('摘要失败时保留上次数值，首次失败显示占位符', async () => {
    const api = setup()
    mocks.summary.mockRejectedValueOnce(new Error('boom'))
    await api.loadProfile()
    expect(api.creditsValue.value).toBe('—')

    mocks.summary.mockResolvedValue(summaryWith(activeMembership))
    await api.loadProfile(true)
    expect(api.creditsValue.value).toBe('12,345')

    mocks.summary.mockRejectedValueOnce(new Error('boom'))
    await api.loadProfile(true)
    expect(api.creditsValue.value).toBe('12,345')
  })

  it('30s 内重复加载走节流，force 强制刷新', async () => {
    const api = setup()

    await api.loadProfile()
    await api.loadProfile()
    expect(mocks.summary).toHaveBeenCalledTimes(1)

    await api.loadProfile(true)
    expect(mocks.summary).toHaveBeenCalledTimes(2)
  })

  it('未登录不发请求', async () => {
    const api = setup(false)

    await api.loadProfile()

    expect(mocks.summary).not.toHaveBeenCalled()
  })

  it('账号资料为空时补拉一次 /account', async () => {
    localStorage.removeItem('account')
    mocks.currentUser.mockResolvedValue({ data: { id: 'u1', name: '新用户', avatar: '' } })
    const api = setup()

    await api.loadProfile()

    expect(mocks.currentUser).toHaveBeenCalledTimes(1)
    expect(api.displayName.value).toBe('新用户')
  })

  it('reset 清空会员与余额', async () => {
    mocks.summary.mockResolvedValue(summaryWith(activeMembership))
    const api = setup()
    await api.loadProfile()
    expect(api.membershipLabel.value).toBe('专业版')

    api.reset()

    expect(api.membershipLabel.value).toBe('免费用户')
    expect(api.creditsValue.value).toBe('—')
  })

  it('账号头像为空时回退用户名首字', () => {
    const api = setup()
    expect(api.avatarUrl.value).toBe('')
    expect(api.avatarText.value).toBe('林')

    const store = useAccountStore()
    store.update({ name: '林小满', avatar: 'https://cdn/a.png' })
    expect(api.avatarUrl.value).toBe('https://cdn/a.png')
  })
})
