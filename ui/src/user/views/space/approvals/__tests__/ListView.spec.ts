import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ApprovalsListView from '@/user/views/space/approvals/ListView.vue'
import type { ToolConfirmation } from '@/shared/models/tool-confirmation'

const mocks = vi.hoisted(() => ({
  getToolConfirmations: vi.fn(),
  postToolConfirmationConfirm: vi.fn(),
  postToolConfirmationCancel: vi.fn(),
  getSmsNotifyPreference: vi.fn().mockResolvedValue({ enabled: true, available: true }),
  updateSmsNotifyPreference: vi.fn().mockResolvedValue({}),
  messageError: vi.fn(),
  messageSuccess: vi.fn(),
  routeQuery: {} as Record<string, unknown>,
  routerPush: vi.fn(),
}))

vi.mock('@/shared/services/tool-confirmation', () => ({
  getToolConfirmations: mocks.getToolConfirmations,
  postToolConfirmationConfirm: mocks.postToolConfirmationConfirm,
  // 页面走统一入口 confirmToolConfirmation（内部复用 POST confirm），
  // 不是直接调 postToolConfirmationConfirm；沿用同一替身做断言。
  confirmToolConfirmation: mocks.postToolConfirmationConfirm,
  postToolConfirmationCancel: mocks.postToolConfirmationCancel,
  getSmsNotifyPreference: mocks.getSmsNotifyPreference,
  updateSmsNotifyPreference: mocks.updateSmsNotifyPreference,
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: {
    error: mocks.messageError,
    success: mocks.messageSuccess,
  },
}))

// 审批页与「小钰动态」并行加载；未 mock 时真实服务会发请求，
// 使 Promise.all 整体拒绝、审批列表永远拿不到数据。
vi.mock('@/shared/services/proactive-feed', () => ({
  listProactiveFeed: vi.fn().mockResolvedValue({ data: { list: [] } }),
  getProactiveSettings: vi.fn().mockResolvedValue({ data: {} }),
  getProactiveStats: vi.fn().mockResolvedValue({ data: {} }),
  getProactiveTrustStats: vi.fn().mockResolvedValue({ data: {} }),
  markAllFeedRead: vi.fn().mockResolvedValue({}),
  markProactiveFeedRead: vi.fn().mockResolvedValue({}),
  feedbackProactiveFeed: vi.fn().mockResolvedValue({}),
  updateProactiveSettings: vi.fn().mockResolvedValue({}),
}))

vi.mock('@/user/services/goals', () => ({
  addGoalProgress: vi.fn().mockResolvedValue({}),
  getGoal: vi.fn().mockResolvedValue({ data: null }),
  listGoals: vi.fn().mockResolvedValue({ data: { list: [] } }),
}))

vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>()
  return {
    ...actual,
    useRoute: () => ({ query: mocks.routeQuery }),
    useRouter: () => ({ push: mocks.routerPush }),
  }
})

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string) =>
      ({
        'approvals.title': 'Approvals',
        'approvals.subtitle': 'sub',
        'approvals.refresh': 'Refresh',
        'approvals.emptyPending': 'No pending approvals',
        'approvals.emptyHistory': 'No records yet',
        'approvals.emptyHint': 'hint',
        'approvals.tabs.pending': 'Pending',
        'approvals.tabs.confirmed': 'Approved',
        'approvals.tabs.cancelled': 'Cancelled',
        'approvals.tabs.all': 'All',
        'approvals.autoRefreshHint': 'auto',
        'approvals.statusPending': 'Pending',
        'approvals.statusConfirmed': 'Approved',
        'approvals.statusCancelled': 'Cancelled',
        'approvals.details': 'Execution details',
        'approvals.toolInput': 'Arguments',
        'approvals.targetSystem': 'Target system',
        'approvals.targetEnvironment': 'Target environment',
        'approvals.impactScope': 'Impact scope',
        'approvals.rollbackStrategy': 'Rollback strategy',
        'approvals.auditHint': 'Audit hint',
        'approvals.spentCredits': 'Credits',
        'approvals.createdAt': 'Requested',
        'approvals.expiresAt': 'Expires',
        'approvals.expiresIn': 'left',
        'approvals.expired': 'Expired',
        'approvals.gotoConversation': 'View source conversation',
        'approvals.confirm': 'Confirm',
        'approvals.cancel': 'Cancel',
        'approvals.confirmed': 'Confirmed',
        'approvals.cancelled': 'Cancelled',
        'approvals.actionFailed': 'Action failed',
        'approvals.loadFailed': 'Load failed',
        'approvals.riskHigh': 'High',
        'approvals.riskMedium': 'Medium',
        'approvals.riskSensitive': 'Sensitive',
        'approvals.highlightHint': 'From push',
        'approvals.smsNotify': 'SMS alerts',
        'approvals.smsNotifyOn': 'on',
        'approvals.smsNotifyOff': 'off',
        'approvals.smsNotifyFailed': 'failed',
      })[key] ?? key,
  }),
}))

const buttonStub = {
  props: ['loading', 'status', 'size', 'type', 'variant', 'iconOnly', 'disabled', 'title'],
  emits: ['click'],
  template: '<button type="button" @click="$emit(\'click\')"><slot /><slot name="icon" /></button>',
}

const globalStubs = {
  AppPagination: { props: ['total', 'current', 'pageSize'], template: '<div class="app-pagination-stub" />' },
  'a-button': buttonStub,
  'a-spin': { template: '<div><slot /></div>' },
  'a-tag': { template: '<span class="arco-tag"><slot /></span>' },
  'a-tabs': { template: '<div class="a-tabs"><slot /></div>' },
  'a-tab-pane': {
    props: ['title'],
    template: '<div class="a-tab-pane">{{ title }}<slot /></div>',
  },
  'a-modal': {
    props: ['visible'],
    template: '<div v-if="visible" class="a-modal"><slot /></div>',
  },
}

const renderView = async (items: ToolConfirmation[] = [], query: Record<string, unknown> = {}) => {
  mocks.routeQuery = query
  mocks.getToolConfirmations.mockResolvedValue({ items, total: items.length })
  mocks.postToolConfirmationConfirm.mockResolvedValue({ data: {} })
  mocks.postToolConfirmationCancel.mockResolvedValue({ data: {} })

  const wrapper = mount(ApprovalsListView, {
    global: { stubs: globalStubs },
  })
  await flushPromises()
  return wrapper
}

const pendingItem: ToolConfirmation = {
  id: 'conf-1',
  tool_name: 'os_terminal',
  risk_level: 'high',
  tool_input: { command: 'rm -rf /tmp/x' },
  status: 'pending',
  spent_credits: 3,
  reason: 'Agent 调用高风险工具',
  execution_summary: '执行命令',
  target_system: '本机终端',
  conversation_id: 'conv-1',
  conversation_name: '测试会话',
  expires_at: '2099-10-11T00:00:00',
  created_at: '2026-10-04T00:00:00',
  updated_at: '2026-10-04T00:00:00',
}

describe('ApprovalsListView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('loads pending approvals and renders them with tabs', async () => {
    const wrapper = await renderView([pendingItem])

    expect(mocks.getToolConfirmations).toHaveBeenCalledWith({
      status: 'pending',
      current_page: 1,
      page_size: 20,
    })
    expect(wrapper.text()).toContain('os_terminal')
    expect(wrapper.text()).toContain('执行命令')
    expect(wrapper.text()).toContain('Requested')
    // 状态标签页与自动刷新提示
    expect(wrapper.text()).toContain('Pending')
    expect(wrapper.text()).toContain('Approved')
    expect(wrapper.text()).toContain('All')
    expect(wrapper.text()).toContain('auto')
  })

  it('shows empty state without pending items', async () => {
    const wrapper = await renderView([])

    expect(wrapper.text()).toContain('No pending approvals')
  })

  it('highlights the confirmation opened from a push deep link', async () => {
    const wrapper = await renderView([pendingItem], { confirmation_id: 'conf-1' })

    expect(wrapper.text()).toContain('From push')
  })

  it('renders execution details (arguments and target)', async () => {
    const wrapper = await renderView([pendingItem])

    expect(wrapper.text()).toContain('Execution details')
    expect(wrapper.text()).toContain('Arguments')
    expect(wrapper.text()).toContain('rm -rf /tmp/x')
    expect(wrapper.text()).toContain('Target system')
    expect(wrapper.text()).toContain('本机终端')
  })

  it('jumps to the source conversation when its name is shown', async () => {
    const wrapper = await renderView([pendingItem])

    const link = wrapper.findAll('button').find((b) => b.text().includes('View source conversation'))
    expect(link).toBeTruthy()
    await link!.trigger('click')

    expect(mocks.routerPush).toHaveBeenCalledWith({
      path: '/home',
      query: { conversation_id: 'conv-1' },
    })
  })

  it('confirms an approval and removes it from the list', async () => {
    const wrapper = await renderView([pendingItem])

    const confirmButton = wrapper.findAll('button').find((button) => button.text() === 'Confirm')
    await confirmButton!.trigger('click')
    await flushPromises()

    expect(mocks.postToolConfirmationConfirm).toHaveBeenCalledWith('conf-1', false)
    // 成功提示由统一入口 confirmToolConfirmation 内置（服务层 toast），
    // 页面不再重复 Message.success；这里只断言请求与列表移除。
    expect(wrapper.text()).not.toContain('os_terminal')
  })

  it('cancels an approval via the confirm modal', async () => {
    const wrapper = await renderView([pendingItem])

    // 列表内「取消操作」→ 打开确认弹窗
    const cancelButton = wrapper.findAll('button').find((button) => button.text() === 'Cancel')
    await cancelButton!.trigger('click')
    await flushPromises()

    // 弹窗内确认按钮（AppConfirmModal 的确认按钮同样使用 approvals.cancel 文案）
    const modalButton = wrapper.findAll('.a-modal button').find((b) => b.text() === 'Cancel')
    expect(modalButton).toBeTruthy()
    await modalButton!.trigger('click')
    await flushPromises()

    expect(mocks.postToolConfirmationCancel).toHaveBeenCalledWith('conf-1')
    expect(mocks.messageSuccess).toHaveBeenCalledWith('Cancelled')
    expect(wrapper.text()).not.toContain('os_terminal')
  })

  it('reports load failures', async () => {
    mocks.getToolConfirmations.mockRejectedValue(new Error('boom'))
    mount(ApprovalsListView, {
      global: { stubs: globalStubs },
    })
    await flushPromises()

    expect(mocks.messageError).toHaveBeenCalledWith('Load failed')
  })

  it('shows the sms notify switch when the channel is ready', async () => {
    const wrapper = await renderView([])

    expect(wrapper.text()).toContain('SMS alerts')
  })

  it('hides the sms notify switch when the channel is not ready', async () => {
    mocks.getSmsNotifyPreference.mockResolvedValueOnce({ enabled: true, available: false })

    const wrapper = await renderView([])

    expect(wrapper.text()).not.toContain('SMS alerts')
  })

  it('执行摘要按 Markdown 渲染（表格 / 列表不再以源码形式展示）', async () => {
    const wrapper = await renderView([
      {
        ...pendingItem,
        execution_summary: [
          '| 项目 | 结果 |',
          '| --- | --- |',
          '| 状态 | 完成 |',
          '',
          '- 步骤一',
          '- 步骤二',
        ].join('\n'),
      },
    ])

    expect(wrapper.find('.markdown-content table').exists()).toBe(true)
    expect(wrapper.findAll('.markdown-content li')).toHaveLength(2)
    expect(wrapper.text()).toContain('步骤一')
    // 原始 Markdown 源码不再直接出现
    expect(wrapper.text()).not.toContain('| --- |')
  })
})
