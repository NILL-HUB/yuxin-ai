import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import MobileSessions from '../MobileSessions.vue'

const mocks = vi.hoisted(() => ({
  getConversationPlacements: vi.fn(),
  getRecentConversations: vi.fn(),
  getScheduleGroups: vi.fn(),
  push: vi.fn(),
}))

vi.mock('@/shared/services/conversation', () => ({
  getConversationPlacements: mocks.getConversationPlacements,
  getRecentConversations: mocks.getRecentConversations,
  getScheduleGroups: mocks.getScheduleGroups,
}))

// 子组件（MobilePlacePicker）会引入该服务；mock 掉可避免真实 request.ts 拉进整个 router。
vi.mock('@/shared/services/desktop-device', () => ({
  listDesktopDevices: vi.fn(async () => ({ data: [] })),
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

/**
 * 位置提示只读 `/conversations/placements` 的 `online`（服务端按机器身份归并
 * 后的唯一权威）——组件不再拉设备列表按 device_id 自行比对。
 */
const mountPage = async (state: 'online' | 'offline' | 'removed') => {
  mocks.getConversationPlacements.mockResolvedValue({
    data:
      state === 'removed'
        ? []
        : [
            {
              type: 'device',
              device_id: 'dev-1',
              name: '设备A',
              online: state === 'online',
              machine_key: 'win|win32|x64',
              count: 1,
              last_active_at: 0,
            },
          ],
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

  const wrapper = mount(MobileSessions, { global: { stubs } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('MobileSessions（设备位置提示）', () => {
  it('位置离线时提示历史可看、需打开桌面端才能继续执行', async () => {
    const wrapper = await mountPage('offline')
    const text = wrapper.text()
    expect(text).toContain('当前离线')
    expect(text).toContain('历史会话仍可查看')
    // 历史会话仍然渲染（不是空列表）
    expect(text).toContain('旧会话')
  })

  it('位置在线时不显示提示', async () => {
    const wrapper = await mountPage('online')
    expect(wrapper.text()).not.toContain('当前离线')
    expect(wrapper.text()).toContain('旧会话')
  })

  it('位置已从聚合中消失时提示不能再执行', async () => {
    const wrapper = await mountPage('removed')
    expect(wrapper.text()).toContain('已解绑')
  })

  it('旧 device_id 被解绑但同机新身份在线时，按位置聚合的 online 判在线', async () => {
    // 回归：2026-12-03 实测「解绑了还说离线」——机器以新 device_id 在线，
    // 会话绑着旧 device_id，位置聚合必须给出 online=true。
    const wrapper = await mountPage('online')
    expect(wrapper.text()).not.toContain('当前离线')
  })
})
