import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  getAgentEvolutionOverview: vi.fn(),
  listCapabilityGaps: vi.fn(),
  getToolProposalStats: vi.fn(),
  listToolProposals: vi.fn(),
  listToolLifecycleRecords: vi.fn(),
  getToolLifecycleConfig: vi.fn(),
  push: vi.fn(),
}))

vi.mock('@/shared/services/admin-agent-evolution', () => ({
  getAgentEvolutionOverview: mocks.getAgentEvolutionOverview,
}))
vi.mock('@/admin/services/admin-tool-market', () => ({
  listCapabilityGaps: mocks.listCapabilityGaps,
  getToolProposalStats: mocks.getToolProposalStats,
  listToolProposals: mocks.listToolProposals,
  listToolLifecycleRecords: mocks.listToolLifecycleRecords,
  getToolLifecycleConfig: mocks.getToolLifecycleConfig,
}))
vi.mock('vue-router', () => ({
  useRouter: () => ({ push: mocks.push }),
}))

import AgentEvolutionView from '@/admin/views/AgentEvolutionView.vue'

const passthrough = { template: '<div><slot /></div>' }

const mountView = () =>
  mount(AgentEvolutionView, {
    global: {
      stubs: {
        'a-input': passthrough,
        'a-spin': passthrough,
        'a-empty': passthrough,
        'a-button': passthrough,
        'a-pagination': passthrough,
      },
    },
  })

describe('AgentEvolutionView（App + 工具观测整合）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.getAgentEvolutionOverview.mockResolvedValue({
      data: {
        items: [
          {
            signature: '每周整理周报',
            category: 'office',
            app_id: 'app-1',
            app_name: '周报助手',
            status: 'published',
            managed: true,
            sample_count: 3,
            evolution_count: 2,
            last_evolved_at: null,
            last_error: '',
            episodes: 5,
            used_episodes: 4,
            resolved: 4,
            failed: 1,
          },
        ],
        totals: { managed: 1, published: 1 },
      },
    })
    mocks.listCapabilityGaps.mockResolvedValue({
      data: {
        list: [
          {
            gap_key: 'gap.pdf',
            descriptor: '缺少 PDF 表格解析',
            count: 5,
            accounts: 2,
            last_seen: null,
          },
        ],
      },
    })
    mocks.getToolProposalStats.mockResolvedValue({
      data: { status_distribution: { pending: 1, approved: 2, applied: 3 } },
    })
    mocks.listToolProposals.mockResolvedValue({
      data: {
        list: [
          {
            id: 'proposal-1',
            gap_key: 'gap.pdf',
            gap_descriptor: 'PDF 表格解析工具提案',
            approval_tier: 'C',
            status: 'pending',
            created_at: 1700000000,
          },
        ],
      },
    })
    mocks.listToolLifecycleRecords.mockImplementation(
      async (params: { action?: string }) => {
        if (params?.action === 'tool_lifecycle.retired') {
          return { data: { paginator: { total_record: 4 } } }
        }
        return {
          data: {
            list: [
              {
                id: 'record-1',
                action: 'tool_lifecycle.retired',
                tool_id: 'mcp:pdf',
                created_at: 1700000000,
              },
            ],
            paginator: { total_record: 1 },
          },
        }
      },
    )
    mocks.getToolLifecycleConfig.mockResolvedValue({
      data: {
        tool_lifecycle: {
          usage_warmup_days: 14,
          idle_warn_days: 30,
          idle_retire_days: 90,
          min_success_sample: 20,
          min_success_rate: 0.6,
          sweep_dry_run: false,
        },
      },
    })
  })

  it('默认展示 App 进化档案，并可切换到工具进化档案', async () => {
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.text()).toContain('App 进化档案')
    expect(wrapper.text()).toContain('周报助手')

    const toolTab = wrapper
      .findAll('button')
      .find((button) => button.text() === '工具进化档案')
    expect(toolTab).toBeTruthy()
    await toolTab!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('缺少 PDF 表格解析')
    expect(wrapper.text()).toContain('PDF 表格解析工具提案')
    expect(wrapper.text()).toContain('mcp:pdf')
    expect(wrapper.text()).toContain('使用观察期 14 天')
  })

  it('工具区块接口失败时只提示局部错误', async () => {
    mocks.listCapabilityGaps.mockRejectedValue(new Error('network'))
    const wrapper = mountView()
    await flushPromises()

    const toolTab = wrapper
      .findAll('button')
      .find((button) => button.text() === '工具进化档案')
    await toolTab!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('加载工具进化数据失败')
    // App 数据不受影响
    expect(wrapper.text()).toContain('App 进化档案')
  })
})
