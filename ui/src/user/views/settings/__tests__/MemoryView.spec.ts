import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import MemoryView from '@/user/views/settings/MemoryView.vue'

const mocks = vi.hoisted(() => ({
  getMemoryGraph: vi.fn(),
  getClusterSubgraph: vi.fn(),
  getMemoryDetail: vi.fn(),
  getMemoryDigest: vi.fn(),
  triggerConsolidation: vi.fn(),
  listSkills: vi.fn(),
  editMemory: vi.fn(),
  softDeleteMemory: vi.fn(),
  hardDeleteMemory: vi.fn(),
  decayMemory: vi.fn(),
  getMemoryTimeline: vi.fn(),
  messageSuccess: vi.fn(),
  messageError: vi.fn(),
}))

vi.mock('@/user/services/memory-graph', () => ({
  getMemoryGraph: mocks.getMemoryGraph,
  getClusterSubgraph: mocks.getClusterSubgraph,
  getMemoryDetail: mocks.getMemoryDetail,
  getMemoryDigest: mocks.getMemoryDigest,
  triggerConsolidation: mocks.triggerConsolidation,
  listSkills: mocks.listSkills,
  editMemory: mocks.editMemory,
  softDeleteMemory: mocks.softDeleteMemory,
  hardDeleteMemory: mocks.hardDeleteMemory,
  decayMemory: mocks.decayMemory,
  getMemoryTimeline: mocks.getMemoryTimeline,
}))

vi.mock('@/shared/services/privacy', () => ({
  getPrivacyStatus: vi.fn().mockResolvedValue({
    enabled: false,
    pin_set_at: null,
    locked_until: null,
  }),
  verifyPrivacyPin: vi.fn(),
}))

vi.mock('@/shared/stores/privacy', () => ({
  getPrivacyToken: () => '',
  setPrivacyUnlock: vi.fn(),
  setPrivacyEnabled: vi.fn(),
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: {
    success: mocks.messageSuccess,
    error: mocks.messageError,
    warning: vi.fn(),
  },
}))

vi.mock('@/shared/stores/account', () => ({
  useAccountStore: () => ({
    account: { id: 'test-user-id' },
  }),
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) => {
      const map: Record<string, string> = {
        'memory.graph.pageTitle': '记忆图谱',
        'memory.graph.pageDescription': '以图谱方式查看和管理你的记忆',
        'memory.graph.graphTab': '记忆图谱',
        'memory.graph.selectClusterHint': '点击上方分类查看记忆子图',
        'memory.graph.totalNodes': `共 ${params?.count ?? 0} 条记忆`,
        'memory.graph.lastUpdated': '最近更新',
        'memory.memoryType.entity': '实体记忆',
        'memory.memoryType.episode': '情景记忆',
        'memory.memoryType.profile': '用户画像',
        'memory.memoryType.preference': '偏好',
        'memory.memoryType.aversion': '回避偏好',
        'memory.memoryType.unknown': '其他记忆',
        'memory.memoryTypeDesc.entity': '从对话中抽取的人物、地点、产品等实体',
      }
      return map[key] ?? key
    },
  }),
}))

const slotStub = { template: '<div><slot /></div>' }
const buttonStub = {
  props: ['type', 'size', 'status', 'loading', 'disabled'],
  emits: ['click'],
  template:
    '<button type="button" :disabled="disabled || loading" @click="$emit(\'click\')"><slot /></button>',
}

const renderView = async (graphData: unknown = null) => {
  mocks.getMemoryGraph.mockResolvedValue(
    graphData || {
      user_id: 'test-user-id',
      clusters: [
        { memory_type: 'profile', node_count: 5, last_updated_at: '2026-07-01T00:00:00Z' },
        { memory_type: 'preference', node_count: 3, last_updated_at: '2026-07-02T00:00:00Z' },
      ],
      total_nodes: 8,
    },
  )
  mocks.getClusterSubgraph.mockResolvedValue({ nodes: [], edges: [], truncated: false })
  mocks.getMemoryDetail.mockResolvedValue({ memory_id: '', content: '', related: [] })
  mocks.getMemoryDigest.mockResolvedValue({ user_id: 'test-user-id', digest: '', cached: false })
  mocks.triggerConsolidation.mockResolvedValue({
    user_id: 'test-user-id',
    success: true,
    total_items: 0,
    phase_results: {},
    errors: [],
    task_id: null,
  })
  mocks.listSkills.mockResolvedValue({ user_id: 'test-user-id', skills: [], total: 0 })

  const wrapper = mount(MemoryView, {
    global: {
      stubs: {
        'a-button': buttonStub,
        'a-tabs': slotStub,
        'a-tab-pane': slotStub,
        'a-spin': slotStub,
        'a-tag': slotStub,
        'a-modal': slotStub,
        'a-form': slotStub,
        'a-form-item': slotStub,
        'a-textarea': slotStub,
        'a-slider': slotStub,
        'a-popconfirm': slotStub,
        'icon-refresh': { template: '<i />' },
        'icon-bookmark': { template: '<i />' },
        'icon-bulb': { template: '<i />' },
        'icon-edit': { template: '<i />' },
        'icon-delete': { template: '<i />' },
        'icon-minus-circle': { template: '<i />' },
        MemoryGraphView: true,
        MemoryNodeDetail: true,
        RecycleBinDeleteModal: true,
      },
    },
  })
  await flushPromises()
  return wrapper
}

describe('MemoryView', () => {
  it('renders the page title', async () => {
    const wrapper = await renderView()
    expect(wrapper.text()).toContain('记忆图谱')
  })

  it('loads graph data on mount', async () => {
    await renderView()
    expect(mocks.getMemoryGraph).toHaveBeenCalledWith('test-user-id')
  })

  it('renders the consolidate button', async () => {
    const wrapper = await renderView()
    expect(wrapper.text()).toContain('巩固记忆')
  })

  it('triggers consolidation on button click', async () => {
    const wrapper = await renderView()
    const btn = wrapper.find('[data-test="consolidate-btn"]')
    await btn.trigger('click')
    await flushPromises()
    expect(mocks.triggerConsolidation).toHaveBeenCalledWith('test-user-id')
    expect(mocks.messageSuccess).toHaveBeenCalled()
  })

  it('renders semantic labels instead of raw memory type enums', async () => {
    const wrapper = await renderView({
      user_id: 'test-user-id',
      clusters: [
        { memory_type: 'aversion', node_count: 2, last_updated_at: '2026-07-01T00:00:00Z' },
        { memory_type: 'legacy_unmapped', node_count: 1, last_updated_at: '2026-07-01T00:00:00Z' },
      ],
      total_nodes: 3,
    })
    expect(wrapper.text()).toContain('回避偏好')
    expect(wrapper.text()).toContain('其他记忆')
    expect(wrapper.text()).not.toContain('aversion')
    expect(wrapper.text()).not.toContain('legacy_unmapped')
  })

  it('renders markdown digest returned by backend', async () => {
    const wrapper = await renderView()
    mocks.getMemoryDigest.mockResolvedValueOnce({
      user_id: 'test-user-id',
      digest:
        '# 用户记忆摘要\n\n## 用户画像\n\n**偏好** 简洁新闻\n\n## 已习得技能\n\n- 暂无',
      cached: true,
    })

    const digestTab = wrapper.find('[data-testid="mem-tab-digest"]')
    expect(digestTab).toBeTruthy()
    await digestTab!.trigger('click')
    await flushPromises()

    const card = wrapper.find('.mem-digest-text')
    expect(card.exists()).toBe(true)
    expect(card.html()).toContain('<h1')
    expect(card.html()).toContain('<h2')
  })
})

describe('MemoryView timeline tab', () => {
  it('renders daily summary first and folds raw entries', async () => {
    mocks.getMemoryTimeline.mockResolvedValue({
      days: [
        {
          date: '2026-11-09',
          summary: {
            memory_id: 'd1',
            content: '当天摘要：学陶艺',
            created_at: '2026-11-10T01:00:00',
            digest_kind: 'daily',
          },
          items: [
            {
              memory_id: 'm1',
              content: '去公园走了两圈',
              created_at: null,
              digest_kind: 'raw',
            },
          ],
          total: 2,
        },
      ],
      periods: [],
      total: 2,
    })
    const wrapper = await renderView()
    await flushPromises()
    const tab = wrapper.find('[data-testid="mem-tab-timeline"]')
    expect(tab.exists()).toBe(true)
    await tab.trigger('click')
    await flushPromises()

    expect(mocks.getMemoryTimeline).toHaveBeenCalled()
    // 摘要直接可见（断言**正文真的渲染**：曾因把 prop 写成 :text 导致内容一直是空的）
    const summary = wrapper.find('[data-testid="mem-timeline-summary"]')
    expect(summary.exists()).toBe(true)
    expect(summary.text()).toContain('当天摘要：学陶艺')
    // raw 流水默认折叠
    expect(wrapper.findAll('[data-testid="mem-timeline-item"]').length).toBe(0)

    await wrapper.find('[data-testid="mem-timeline-toggle-2026-11-09"]').trigger('click')
    await flushPromises()
    const items = wrapper.findAll('[data-testid="mem-timeline-item"]')
    expect(items.length).toBe(1)
    expect(items[0].text()).toContain('去公园走了两圈')
    // 时间线 tab 不应泄漏技能 tab 的空状态（曾因 skills 用 v-else 挂在别的链上）
    expect(wrapper.text()).not.toContain('暂无涌现技能')
  })

  it('renders weekly / monthly summaries in the period section', async () => {
    mocks.getMemoryTimeline.mockResolvedValue({
      days: [],
      periods: [
        {
          memory_id: 'w1',
          content: '这一周：学陶艺、逛公园',
          created_at: '2026-11-10T02:00:00',
          digest_kind: 'weekly',
          period_start: '2026-11-03',
          period_end: '2026-11-09',
        },
      ],
      total: 1,
    })
    const wrapper = await renderView()
    await flushPromises()
    await wrapper.find('[data-testid="mem-tab-timeline"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="mem-timeline-periods"]').exists()).toBe(true)
    expect(wrapper.findAll('[data-testid="mem-timeline-period"]').length).toBe(1)
  })
})
