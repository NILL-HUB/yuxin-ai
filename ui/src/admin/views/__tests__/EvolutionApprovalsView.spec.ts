import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  listAgentProposals: vi.fn(),
  approveAgentProposal: vi.fn(),
  rejectAgentProposal: vi.fn(),
  listToolProposals: vi.fn(),
  approveToolProposal: vi.fn(),
  rejectToolProposal: vi.fn(),
  hasPermission: vi.fn(),
}))

vi.mock('@/admin/services/admin-agent-proposals', () => ({
  listAgentProposals: mocks.listAgentProposals,
  approveAgentProposal: mocks.approveAgentProposal,
  rejectAgentProposal: mocks.rejectAgentProposal,
}))
vi.mock('@/admin/services/admin-tool-market', () => ({
  listToolProposals: mocks.listToolProposals,
  approveToolProposal: mocks.approveToolProposal,
  rejectToolProposal: mocks.rejectToolProposal,
}))
vi.mock('@/shared/stores/admin', () => ({
  useAdminStore: () => ({ hasPermission: mocks.hasPermission }),
}))
vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
}))

import EvolutionApprovalsView from '@/admin/views/EvolutionApprovalsView.vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppModal from '@/shared/components/AppModal.vue'

const passthrough = { template: '<div><slot /></div>' }

const mountView = () =>
  mount(EvolutionApprovalsView, {
    global: {
      stubs: {
        'a-input': passthrough,
        'a-select': passthrough,
        'a-spin': passthrough,
        'a-empty': passthrough,
        'a-pagination': passthrough,
        'a-modal': passthrough,
        'a-textarea': passthrough,
        'a-button': passthrough,
      },
    },
  })

describe('EvolutionApprovalsView', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.hasPermission.mockReturnValue(true)
    mocks.listAgentProposals.mockResolvedValue({
      data: {
        list: [
          {
            id: 'agent-1',
            status: 'pending',
            proposer_agent: 'conductor',
            requirement: '整理每周周报',
            draft_config: { name: '周报助手', tools: [{}], knowledge_base_ids: [] },
            similar_agents: [],
            created_at: 1700000000,
          },
        ],
      },
    })
    mocks.listToolProposals.mockResolvedValue({
      data: {
        list: [
          {
            id: 'tool-1',
            status: 'pending',
            gap_key: 'gap.x',
            gap_descriptor: '缺少 PDF 表格解析',
            approval_tier: 'C',
            risk_level: 'medium',
            selected_candidate: { source: 'mcp', title: 'pdf-parser' },
            created_at: 1700000100,
          },
        ],
      },
    })
    mocks.approveAgentProposal.mockResolvedValue({})
    mocks.approveToolProposal.mockResolvedValue({})
  })

  it('同时展示 App 与工具两类待审批提案', async () => {
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.text()).toContain('整理每周周报')
    expect(wrapper.text()).toContain('缺少 PDF 表格解析')
    expect(mocks.listAgentProposals).toHaveBeenCalledWith(
      expect.objectContaining({ status: 'pending' }),
    )
    expect(mocks.listToolProposals).toHaveBeenCalledWith(
      expect.objectContaining({ status: 'pending' }),
    )
  })

  it('批准 App 提案调用对应接口', async () => {
    const wrapper = mountView()
    await flushPromises()

    // 第一行是较新的工具提案（created_at 更大），找到行内“批准”按钮
    const approveButtons = wrapper
      .findAllComponents(AppButton)
      .filter((button) => button.text() === '批准')
    expect(approveButtons.length).toBeGreaterThan(0)
    await approveButtons[0].vm.$emit('click')
    await flushPromises()

    const modal = wrapper.findComponent(AppModal)
    modal.vm.$emit('confirm')
    await flushPromises()

    // 最新一条是工具提案
    expect(mocks.approveToolProposal).toHaveBeenCalledWith('tool-1')
  })

  it('无权限时不打开审批弹窗', async () => {
    mocks.hasPermission.mockReturnValue(false)
    const wrapper = mountView()
    await flushPromises()

    const approveButtons = wrapper
      .findAllComponents(AppButton)
      .filter((button) => button.text() === '批准')
    await approveButtons[0].vm.$emit('click')
    await flushPromises()

    expect(wrapper.findComponent(AppModal).props('visible')).toBe(false)
    expect(mocks.approveToolProposal).not.toHaveBeenCalled()
  })
})
