import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import WidgetSessionsView from '../WidgetSessionsView.vue'

const mocks = vi.hoisted(() => ({
  getRecentConversations: vi.fn(),
  getConversationPlacements: vi.fn(),
  deleteConversation: vi.fn(),
  updateConversationName: vi.fn(),
}))

vi.mock('@/shared/services/conversation', () => ({
  getRecentConversations: mocks.getRecentConversations,
  getConversationPlacements: mocks.getConversationPlacements,
  deleteConversation: mocks.deleteConversation,
  updateConversationName: mocks.updateConversationName,
}))

// 组件已不再拉设备列表判定在线态；mock 仅为防止子模块把 request.ts 带进 router。
vi.mock('@/shared/services/desktop-device', () => ({
  listDesktopDevices: vi.fn(async () => ({ data: [] })),
}))

const stubs = {
  'a-dropdown': { template: '<div><slot /></div>' },
  'a-doption': { template: '<button><slot /></button>' },
  'icon-message': { template: '<i />' },
}

const mountView = async (online: boolean) => {
  mocks.getRecentConversations.mockResolvedValue({
    data: [
      {
        id: 'c1',
        name: '设备会话',
        human_message: '你好',
        desktop_device_id: 'old-device',
        latest_message_at: 1_790_000_000,
        created_at: 1_790_000_000,
      },
    ],
  })
  mocks.getConversationPlacements.mockResolvedValue({
    data: [
      {
        type: 'device',
        device_id: 'old-device',
        name: 'WIN-SKJR7V57HO7',
        online,
        machine_key: 'win-skjr7v57ho7|win32|x64',
        count: 1,
        last_active_at: 1_790_000_000,
      },
    ],
  })

  const wrapper = mount(WidgetSessionsView, { props: { visible: true }, global: { stubs } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('WidgetSessionsView（按位置分组）', () => {
  it('位置聚合判在线时不显示「离线 · 历史可看」', async () => {
    // 回归 2026-12-03：旧 device_id 被解绑、同机新身份在线，组件若自己拿
    // 设备列表按 device_id 比对会把整组误标离线。
    const wrapper = await mountView(true)
    expect(wrapper.text()).toContain('WIN-SKJR7V57HO7')
    expect(wrapper.text()).not.toContain('离线')
  })

  it('位置聚合判离线时显示「离线 · 历史可看」', async () => {
    const wrapper = await mountView(false)
    expect(wrapper.text()).toContain('WIN-SKJR7V57HO7')
    expect(wrapper.text()).toContain('离线 · 历史可看')
  })
})
