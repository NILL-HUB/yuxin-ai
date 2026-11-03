import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import WorkItemsPanel from '@/user/views/space/approvals/WorkItemsPanel.vue'
import AppButton from '@/shared/components/AppButton.vue'

const mocks = vi.hoisted(() => ({
  listWorkItems: vi.fn(),
  getProactiveFeedAttentionCount: vi.fn(),
  resumeWorkItem: vi.fn(),
  cancelWorkItem: vi.fn(),
  messageError: vi.fn(),
  messageSuccess: vi.fn(),
}))

vi.mock('@/shared/services/work-items', () => ({
  listWorkItems: mocks.listWorkItems,
  resumeWorkItem: mocks.resumeWorkItem,
  cancelWorkItem: mocks.cancelWorkItem,
}))

vi.mock('@/shared/services/proactive-feed', () => ({
  getProactiveFeedAttentionCount: mocks.getProactiveFeedAttentionCount,
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: { error: mocks.messageError, success: mocks.messageSuccess },
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params?.count !== undefined ? `${key}:${params.count}` : key,
  }),
}))

const item = {
  id: 'w1',
  kind: 'chat_run',
  ref_id: 'r1',
  title: '长任务',
  summary: '正在处理',
  state: 'failed',
  state_reason: '模型中断',
  priority: 'normal',
  conversation_id: '',
  message_id: '',
  assignment: { run_id: 'r1' },
  last_report: { kind: 'failed', summary: '中断' },
  resumable: true,
  resume_kind: 'chat_run',
  mandate: null,
  events: [],
  created_at: '2026-11-03T00:00:00Z',
  updated_at: '2026-11-03T00:00:00Z',
  ended_at: '',
}

describe('WorkItemsPanel', () => {
  beforeEach(() => {
    mocks.listWorkItems.mockReset().mockResolvedValue({
      data: { items: [item], total: 1, page: 1, page_size: 50 },
    })
    mocks.getProactiveFeedAttentionCount.mockReset().mockResolvedValue({ data: { count: 1 } })
    mocks.resumeWorkItem.mockReset().mockResolvedValue({ data: {} })
    mocks.cancelWorkItem.mockReset().mockResolvedValue({ data: {} })
  })

  it('loads work items and attention count', async () => {
    const wrapper = mount(WorkItemsPanel)
    await flushPromises()

    expect(mocks.listWorkItems).toHaveBeenCalledWith({
      state: 'needs_person',
      page: 1,
      page_size: 50,
    })
    expect(mocks.getProactiveFeedAttentionCount).toHaveBeenCalled()
    expect(wrapper.text()).toContain('长任务')
  })

  it('resumes a resumable work item', async () => {
    const wrapper = mount(WorkItemsPanel)
    await flushPromises()

    const buttons = wrapper.findAllComponents(AppButton)
    const resume = buttons.find((button) => button.text().includes('approvals.workItems.resume'))
    expect(resume).toBeTruthy()
    await resume!.trigger('click')
    await flushPromises()

    expect(mocks.resumeWorkItem).toHaveBeenCalledWith('w1')
  })
})
