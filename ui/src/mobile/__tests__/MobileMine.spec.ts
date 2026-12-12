import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import MobileMine from '../MobileMine.vue'

const mocks = vi.hoisted(() => ({
  getConversationPlacements: vi.fn(),
  getCurrentUser: vi.fn(),
  getMembershipSummary: vi.fn(),
  logout: vi.fn(),
}))

vi.mock('@/shared/services/conversation', () => ({
  getConversationPlacements: mocks.getConversationPlacements,
}))

vi.mock('@/shared/services/account', () => ({
  getCurrentUser: mocks.getCurrentUser,
}))

vi.mock('@/shared/services/billing', () => ({
  getMembershipSummary: mocks.getMembershipSummary,
}))

vi.mock('@/shared/services/auth', () => ({
  logout: mocks.logout,
}))

vi.mock('@/shared/utils/request', () => ({
  get: vi.fn(),
  post: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn(), replace: vi.fn() }),
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: { error: vi.fn(), success: vi.fn() },
  Modal: { confirm: vi.fn() },
}))

// 页面依赖 pinia store；单测不引导 pinia 实例，这里给出最小替身
vi.mock('@/shared/stores/account', () => ({
  useAccountStore: () => ({
    account: { name: '测试用户', avatar: '' },
    update: vi.fn(),
  }),
}))

vi.mock('@/shared/stores/credential', () => ({
  useCredentialStore: () => ({ credential: {}, clear: vi.fn() }),
}))

vi.mock('@/shared/theme', () => ({
  THEME_OPTIONS: [],
  useTheme: () => ({ themeId: 'barbie', isDark: false }),
}))

vi.mock('../use-mobile-shell', () => ({
  useMobileShell: () => ({ setPlace: vi.fn() }),
}))

const stubs = {
  MobileTopBar: { template: '<div />' },
  'icon-right': { template: '<i />' },
  'icon-computer': { template: '<i />' },
  'icon-phone': { template: '<i />' },
  'icon-sun': { template: '<i />' },
  'icon-question-circle': { template: '<i />' },
  'icon-star': { template: '<i />' },
  'icon-share-alt': { template: '<i />' },
  'icon-message': { template: '<i />' },
}

const mountPage = async () => {
  mocks.getConversationPlacements.mockResolvedValue([])
  mocks.getCurrentUser.mockResolvedValue({ data: { name: '测试用户' } })
  mocks.getMembershipSummary.mockResolvedValue({ membership: null, credit_account: { balance: 0 } })
  const wrapper = mount(MobileMine, { global: { stubs } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('MobileMine 下载入口（0.1.7 起移除）', () => {
  it('does not render client download rows in the mine page', async () => {
    const wrapper = await mountPage()

    expect(wrapper.text()).not.toContain('桌面客户端')
    expect(wrapper.text()).not.toContain('Android App')
  })
})
