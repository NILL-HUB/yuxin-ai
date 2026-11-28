import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import MobileMine from '../MobileMine.vue'

const mocks = vi.hoisted(() => ({
  getConversationPlacements: vi.fn(),
  getCurrentUser: vi.fn(),
  getMembershipSummary: vi.fn(),
  getClientDownloads: vi.fn(),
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

vi.mock('@/shared/services/client-downloads', () => ({
  getClientDownloads: mocks.getClientDownloads,
}))

vi.mock('@/shared/services/auth', () => ({
  logout: mocks.logout,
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

const downloadsPayload = (overrides: Record<string, unknown> = {}) => ({
  enabled: true,
  desktop: {
    available: true,
    url: 'https://cdn.example.com/yujianwo-setup.exe',
    version: '0.1.51',
    size: 0,
    source: 'config',
  },
  android: {
    available: true,
    url: 'https://cdn.example.com/yujianwo.apk',
    version: '0.1.0',
    size: 0,
    source: 'config',
  },
  ...overrides,
})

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

describe('MobileMine 客户端下载入口', () => {
  it('renders desktop and android download rows when configured', async () => {
    mocks.getClientDownloads.mockResolvedValue({ data: downloadsPayload() })

    const wrapper = await mountPage()

    expect(wrapper.text()).toContain('桌面客户端')
    expect(wrapper.text()).toContain('Android App')
    const links = wrapper.findAll('a')
    expect(links.some((link) => link.attributes('href') === 'https://cdn.example.com/yujianwo-setup.exe')).toBe(true)
    expect(links.some((link) => link.attributes('href') === 'https://cdn.example.com/yujianwo.apk')).toBe(true)
  })

  it('hides the section when the master switch is off', async () => {
    mocks.getClientDownloads.mockResolvedValue({ data: downloadsPayload({ enabled: false }) })

    const wrapper = await mountPage()

    expect(wrapper.text()).not.toContain('桌面客户端')
  })

  it('hides the section when no platform is available', async () => {
    mocks.getClientDownloads.mockResolvedValue({
      data: downloadsPayload({
        desktop: { available: false, url: '', version: '', size: 0, source: '' },
        android: { available: false, url: '', version: '', size: 0, source: '' },
      }),
    })

    const wrapper = await mountPage()

    expect(wrapper.text()).not.toContain('桌面客户端')
  })

  it('degrades silently when the endpoint fails', async () => {
    mocks.getClientDownloads.mockRejectedValue(new Error('network'))

    const wrapper = await mountPage()

    expect(wrapper.text()).not.toContain('桌面客户端')
  })
})
