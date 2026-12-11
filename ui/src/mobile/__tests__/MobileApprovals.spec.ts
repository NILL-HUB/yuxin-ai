import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import MobileApprovals from '../MobileApprovals.vue'
import type { ToolConfirmation } from '@/shared/models/tool-confirmation'
import type { ProactiveFeedItem } from '@/shared/services/proactive-feed'

const mocks = vi.hoisted(() => ({
  getToolConfirmations: vi.fn(),
  postToolConfirmationConfirm: vi.fn(),
  postToolConfirmationCancel: vi.fn(),
  listProactiveFeed: vi.fn(),
  dismissProactiveFeed: vi.fn(),
  feedbackProactiveFeed: vi.fn(),
  markAllFeedRead: vi.fn(),
  markProactiveFeedRead: vi.fn(),
  push: vi.fn(),
}))

vi.mock('@/shared/services/tool-confirmation', () => ({
  getToolConfirmations: mocks.getToolConfirmations,
  postToolConfirmationConfirm: mocks.postToolConfirmationConfirm,
  postToolConfirmationCancel: mocks.postToolConfirmationCancel,
  // 组件走统一入口 `confirmToolConfirmation`（内含成功提示），断言仍落在底层 POST 上
  confirmToolConfirmation: async (id: string, remember = false) => {
    await mocks.postToolConfirmationConfirm(id, remember)
    return {}
  },
}))

vi.mock('@/shared/services/proactive-feed', () => ({
  listProactiveFeed: mocks.listProactiveFeed,
  dismissProactiveFeed: mocks.dismissProactiveFeed,
  feedbackProactiveFeed: mocks.feedbackProactiveFeed,
  markAllFeedRead: mocks.markAllFeedRead,
  markProactiveFeedRead: mocks.markProactiveFeedRead,
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: mocks.push }),
}))

vi.mock('@/shared/hooks/use-approvals-live', async () => {
  const { ref } = await import('vue')
  return {
    APPROVALS_REFRESH_EVENT: 'approvals:refresh',
    useApprovalsLive: () => ({
      pendingTotal: ref(1),
      proactiveUnread: ref(1),
      attentionTotal: ref(2),
      start: vi.fn(),
      refreshAll: vi.fn().mockResolvedValue(undefined),
      refreshProactiveUnread: vi.fn().mockResolvedValue(undefined),
      decrementProactiveUnread: vi.fn(),
    }),
  }
})

const pendingConfirmation: ToolConfirmation = {
  id: 'c-1',
  tool_name: 'Bash',
  risk_level: 'medium',
  tool_input: { command: 'ls' },
  status: 'pending',
  spent_credits: 0,
  reason: '需要在本机执行脚本',
  execution_summary: '- 第一步\n- 第二步',
  grantable: true,
  created_at: '2026-10-01 10:00:00',
  updated_at: '2026-10-01 10:00:00',
}

const actionItem: ProactiveFeedItem = {
  id: 'f-1',
  kind: 'task_failed',
  title: '定时任务连续失败',
  summary: '建议重新启用并立即运行',
  reason: '你安排的定时任务连续失败',
  payload: { decision: 'confirm' },
  source_type: 'schedule_task_streak',
  source_id: '1',
  priority: 'high',
  status: 'unread',
  feedback: null,
  created_at: '2026-10-01 09:00:00',
}

const feedItem: ProactiveFeedItem = {
  id: 'f-2',
  kind: 'schedule_result',
  title: '定时任务已完成',
  summary: '本次运行成功',
  reason: '你在定时任务里安排了这件事',
  payload: {},
  source_type: 'schedule_task_run',
  source_id: '2',
  priority: 'normal',
  status: 'unread',
  feedback: null,
  created_at: '2026-10-01 08:00:00',
}

const stubs = {
  'icon-menu': { template: '<i />' },
  'icon-refresh': { template: '<i />' },
  'icon-check-circle': { template: '<i />' },
  'icon-exclamation-circle': { template: '<i />' },
  'icon-notification': { template: '<i />' },
  AppButton: {
    props: ['disabled', 'loading'],
    emits: ['click'],
    template:
      '<button class="stub-btn" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  AppTag: { template: '<span class="stub-tag"><slot /></span>' },
  AppModal: {
    props: ['visible'],
    template: '<div v-if="visible" class="stub-modal"><slot /></div>',
  },
  AppConfirmModal: {
    props: ['visible'],
    emits: ['confirm'],
    template:
      '<div v-if="visible" class="stub-confirm"><slot /><button class="stub-confirm-ok" @click="$emit(\'confirm\')">ok</button></div>',
  },
  MarkdownContent: {
    props: ['content'],
    template: '<div class="stub-md">{{ content }}</div>',
  },
}

const mountPage = async () => {
  mocks.getToolConfirmations.mockResolvedValue({
    items: [pendingConfirmation],
    total: 1,
  })
  mocks.listProactiveFeed.mockImplementation(async (params: { scope?: string }) =>
    params?.scope === 'action'
      ? { data: { list: [actionItem], total: 1, page: 1, page_size: 20 } }
      : { data: { list: [feedItem], total: 1, page: 1, page_size: 50 } },
  )
  mocks.postToolConfirmationConfirm.mockResolvedValue({})
  mocks.postToolConfirmationCancel.mockResolvedValue({})
  mocks.dismissProactiveFeed.mockResolvedValue({})
  mocks.feedbackProactiveFeed.mockResolvedValue({})
  mocks.markAllFeedRead.mockResolvedValue({ data: { updated: 1 } })
  mocks.markProactiveFeedRead.mockResolvedValue({})

  const wrapper = mount(MobileApprovals, { global: { stubs } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('MobileApprovals', () => {
  it('renders both pending approvals and proactive action items', async () => {
    const wrapper = await mountPage()

    expect(wrapper.text()).toContain('小钰需要你决定')
    expect(wrapper.text()).toContain('定时任务连续失败')
    expect(wrapper.text()).toContain('Bash')
    expect(wrapper.text()).toContain('第一步')
  })

  it('confirms a pending tool operation and removes it from the list', async () => {
    const wrapper = await mountPage()
    const confirm = wrapper.findAll('.stub-btn').find((button) => button.text() === '确认执行')
    expect(confirm).toBeTruthy()

    await confirm!.trigger('click')
    await flushPromises()

    expect(mocks.postToolConfirmationConfirm).toHaveBeenCalledWith('c-1', false)
    expect(wrapper.text()).not.toContain('Bash')
  })

  it('cancels a pending operation through the confirm dialog', async () => {
    const wrapper = await mountPage()
    const cancel = wrapper.findAll('.stub-btn').find((button) => button.text() === '取消操作')
    expect(cancel).toBeTruthy()

    await cancel!.trigger('click')
    await wrapper.get('.stub-confirm-ok').trigger('click')
    await flushPromises()

    expect(mocks.postToolConfirmationCancel).toHaveBeenCalledWith('c-1')
  })

  it('switches to the feed tab and dismisses an item', async () => {
    const wrapper = await mountPage()
    const feedTab = wrapper
      .findAll('.m-seg__item')
      .find((button) => button.text().includes('小钰动态'))
    expect(feedTab).toBeTruthy()

    await feedTab!.trigger('click')
    await flushPromises()

    expect(mocks.listProactiveFeed).toHaveBeenCalledWith(
      expect.objectContaining({ scope: 'pending' }),
    )
    expect(wrapper.text()).toContain('定时任务已完成')

    const gotIt = wrapper.findAll('.stub-btn').find((button) => button.text() === '知道了')
    expect(gotIt).toBeTruthy()
    await gotIt!.trigger('click')
    await flushPromises()

    expect(mocks.dismissProactiveFeed).toHaveBeenCalledWith('f-2')
  })
})
