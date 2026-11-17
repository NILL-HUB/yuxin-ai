import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import MobileSessions from '../MobileSessions.vue'

const mocks = vi.hoisted(() => ({
  getConversationPlacements: vi.fn(),
  getRecentConversations: vi.fn(),
  getScheduleGroups: vi.fn(),
  listDesktopDevices: vi.fn(),
  push: vi.fn(),
}))

vi.mock('@/shared/services/conversation', () => ({
  getConversationPlacements: mocks.getConversationPlacements,
  getRecentConversations: mocks.getRecentConversations,
  getScheduleGroups: mocks.getScheduleGroups,
}))

vi.mock('@/shared/services/desktop-device', () => ({
  listDesktopDevices: mocks.listDesktopDevices,
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: { place: 'dev-1' } }),
  useRouter: () => ({ push: mocks.push, back: vi.fn(), replace: vi.fn() }),
}))

const stubs = {
  'icon-refresh': { template: '<i />' },
  'icon-plus': { template: '<i />' },
  'icon-left': { template: '<i />' },
  'icon-right': { template: '<i />' },
  'icon-check': { template: '<i />' },
  'icon-swap': { template: '<i />' },
  'icon-message': { template: '<i />' },
  'icon-computer': { template: '<i />' },
  'icon-exclamation-circle': { template: '<i />' },
  MobileTopBar: { template: '<header><slot /><slot name="right" /></header>' },
  MobilePlacePicker: { template: '<div />' },
  MobileScheduleGroupSheet: { template: '<div />' },
}

const mountPage = async (deviceStatus: string | null) => {
  mocks.getConversationPlacements.mockResolvedValue({
    data: [{ type: 'device', device_id: 'dev-1', name: '设备A', count: 1, last_active_at: 0 }],
  })
  mocks.getRecentConversations.mockResolvedValue({
    data: [
      {
        id: 'c1',
        name: '旧会话',
        human_message: '你好',
        desktop_device_id: 'dev-1',
        latest_message_at: 1_790_000_000,
        created_at: 1_790_000_000,
        is_running: false,
      },
    ],
  })
  mocks.getScheduleGroups.mockResolvedValue({ data: [] })
  mocks.listDesktopDevices.mockResolvedValue({
    data:
      deviceStatus === null
        ? []
        : [{ device_id: 'dev-1', name: '设备A', status: deviceStatus, last_seen_at: null }],
  })

  const wrapper = mount(MobileSessions, { global: { stubs } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('MobileSessions（设备位置提示）', () => {
  it('设备离线时提示历史可看、需打开桌面端才能继续执行', async () => {
    const wrapper = await mountPage('offline')
    const text = wrapper.text()
    expect(text).toContain('当前离线')
    expect(text).toContain('历史会话仍可查看')
    // 历史会话仍然渲染（不是空列表）
    expect(text).toContain('旧会话')
  })

  it('设备在线时不显示提示', async () => {
    const wrapper = await mountPage('online')
    expect(wrapper.text()).not.toContain('当前离线')
    expect(wrapper.text()).toContain('旧会话')
  })

  it('设备已解绑时提示不能再执行', async () => {
    const wrapper = await mountPage(null)
    expect(wrapper.text()).toContain('已解绑')
  })
})
