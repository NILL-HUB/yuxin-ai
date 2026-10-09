import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ApprovalsListView from '@/views/space/approvals/ListView.vue'

const mocks = vi.hoisted(() => ({
  getToolConfirmations: vi.fn(),
  postToolConfirmationConfirm: vi.fn(),
  postToolConfirmationCancel: vi.fn(),
  messageError: vi.fn(),
  messageSuccess: vi.fn(),
  routeQuery: {} as Record<string, unknown>,
}))

vi.mock('@/services/tool-confirmation', () => ({
  getToolConfirmations: mocks.getToolConfirmations,
  postToolConfirmationConfirm: mocks.postToolConfirmationConfirm,
  postToolConfirmationCancel: mocks.postToolConfirmationCancel,
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: {
    error: mocks.messageError,
    success: mocks.messageSuccess,
  },
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: mocks.routeQuery }),
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string) =>
      ({
        'approvals.title': 'Approvals',
        'approvals.subtitle': 'sub',
        'approvals.refresh': 'Refresh',
        'approvals.empty': 'No pending approvals',
        'approvals.emptyHint': 'hint',
        'approvals.createdAt': 'Requested',
        'approvals.expiresAt': 'Expires',
        'approvals.conversation': 'Conversation',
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
      })[key] ?? key,
  }),
}))

const buttonStub = {
  props: ['loading', 'status', 'size', 'type'],
  emits: ['click'],
  template: '<button type="button" @click="$emit(\'click\')"><slot /></button>',
}

const popconfirmStub = {
  props: ['content'],
  emits: ['ok'],
  template:
    '<span class="popconfirm"><slot /><button class="popconfirm-ok" type="button" @click="$emit(\'ok\')">ok</button></span>',
}

const renderView = async (items = [], query: Record<string, unknown> = {}) => {
  mocks.routeQuery = query
  mocks.getToolConfirmations.mockResolvedValue({ data: items })
  mocks.postToolConfirmationConfirm.mockResolvedValue({ data: {} })
  mocks.postToolConfirmationCancel.mockResolvedValue({ data: {} })

  const wrapper = mount(ApprovalsListView, {
    global: {
      stubs: {
        'a-button': buttonStub,
        'a-spin': { template: '<div><slot /></div>' },
        'a-tag': { template: '<span class="arco-tag"><slot /></span>' },
        'a-popconfirm': popconfirmStub,
      },
    },
  })
  await flushPromises()
  return wrapper
}

const pendingItem = {
  id: 'conf-1',
  tool_name: 'os_terminal',
  risk_level: 'high' as const,
  tool_input: {},
  status: 'pending' as const,
  spent_credits: 0,
  reason: 'Agent 调用高风险工具',
  execution_summary: '执行命令',
  conversation_id: null,
  expires_at: '2026-10-11T00:00:00',
  created_at: '2026-10-04T00:00:00',
  updated_at: '2026-10-04T00:00:00',
}

describe('ApprovalsListView', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('loads pending approvals and renders them', async () => {
    const wrapper = await renderView([pendingItem])

    expect(mocks.getToolConfirmations).toHaveBeenCalledWith('pending')
    expect(wrapper.text()).toContain('os_terminal')
    expect(wrapper.text()).toContain('执行命令')
    expect(wrapper.text()).toContain('Requested')
  })

  it('shows empty state without pending items', async () => {
    const wrapper = await renderView([])

    expect(wrapper.text()).toContain('No pending approvals')
  })

  it('highlights the confirmation opened from a push deep link', async () => {
    const wrapper = await renderView([pendingItem], { confirmation_id: 'conf-1' })

    expect(wrapper.text()).toContain('From push')
  })

  it('confirms an approval and removes it from the list', async () => {
    const wrapper = await renderView([pendingItem])

    const confirmButton = wrapper.findAll('button').find((button) => button.text() === 'Confirm')
    await confirmButton!.trigger('click')
    await flushPromises()

    expect(mocks.postToolConfirmationConfirm).toHaveBeenCalledWith('conf-1')
    expect(mocks.messageSuccess).toHaveBeenCalledWith('Confirmed')
    expect(wrapper.text()).not.toContain('os_terminal')
  })

  it('cancels an approval via popconfirm', async () => {
    const wrapper = await renderView([pendingItem])

    await wrapper.find('.popconfirm-ok').trigger('click')
    await flushPromises()

    expect(mocks.postToolConfirmationCancel).toHaveBeenCalledWith('conf-1')
    expect(mocks.messageSuccess).toHaveBeenCalledWith('Cancelled')
    expect(wrapper.text()).not.toContain('os_terminal')
  })

  it('reports load failures', async () => {
    mocks.getToolConfirmations.mockRejectedValue(new Error('boom'))
    const wrapper = mount(ApprovalsListView, {
      global: {
        stubs: {
          'a-button': buttonStub,
          'a-spin': { template: '<div><slot /></div>' },
          'a-tag': { template: '<span class="arco-tag"><slot /></span>' },
          'a-popconfirm': popconfirmStub,
        },
      },
    })
    await flushPromises()

    expect(mocks.messageError).toHaveBeenCalledWith('Load failed')
  })
})
