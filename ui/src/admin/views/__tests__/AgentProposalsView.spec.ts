import { flushPromises, shallowMount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AgentProposalsView from '../AgentProposalsView.vue'

const listMock = vi.fn()

vi.mock('@/shared/services/admin-agent-proposals', () => ({
  listAgentProposals: (...args: unknown[]) => listMock(...args),
  approveAgentProposal: vi.fn(),
  rejectAgentProposal: vi.fn(),
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: { success: vi.fn(), error: vi.fn() },
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string, params?: Record<string, unknown>) => (params ? `${key}:${JSON.stringify(params)}` : key) }),
}))

describe('AgentProposalsView', () => {
  beforeEach(() => {
    listMock.mockReset()
    listMock.mockResolvedValue({
      list: [],
      paginator: { total_record: 0, current_page: 1, page_size: 20, total_page: 0 },
    })
  })

  it('loads pending proposals on mount', async () => {
    const wrapper = shallowMount(AgentProposalsView, {
      global: {
        stubs: {
          AppButton: true,
          AppTag: true,
          AppPagination: true,
          AppConfirmModal: true,
          AppModal: true,
        },
      },
    })
    await flushPromises()

    expect(listMock).toHaveBeenCalledWith({
      status: 'pending',
      current_page: 1,
      page_size: 20,
    })
    expect(wrapper.text()).toContain('admin.agentProposals.title')
    expect(wrapper.text()).toContain('admin.agentProposals.empty')
  })
})
