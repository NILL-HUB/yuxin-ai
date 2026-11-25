import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ToolGovernanceView from '@/admin/views/ToolGovernanceView.vue'
import { useAdminStore } from '@/shared/stores/admin'

const mocks = vi.hoisted(() => ({
  listToolPolicies: vi.fn(),
  getToolGovernanceStats: vi.fn(),
  getApprovalInsights: vi.fn(),
  createToolPolicy: vi.fn(),
  updateToolPolicy: vi.fn(),
  deleteToolPolicy: vi.fn(),
  setToolPolicyStatus: vi.fn(),
  batchUpdateRisk: vi.fn(),
  listSubPoolDefinitions: vi.fn(),
  messageError: vi.fn(),
  messageSuccess: vi.fn(),
  modalWarning: vi.fn(),
}))

vi.mock('@/admin/services/admin-tool-governance', () => ({
  listToolPolicies: mocks.listToolPolicies,
  getToolGovernanceStats: mocks.getToolGovernanceStats,
  getApprovalInsights: mocks.getApprovalInsights,
  createToolPolicy: mocks.createToolPolicy,
  updateToolPolicy: mocks.updateToolPolicy,
  deleteToolPolicy: mocks.deleteToolPolicy,
  setToolPolicyStatus: mocks.setToolPolicyStatus,
  batchUpdateRisk: mocks.batchUpdateRisk,
}))
vi.mock('@/admin/services/sub-pool-definition', () => ({
  listSubPoolDefinitions: mocks.listSubPoolDefinitions,
}))
vi.mock('@/admin/components/GovernanceModeBanner.vue', () => ({
  default: { name: 'GovernanceModeBanner', template: '<div class="governance-banner" />' },
}))
vi.mock('@arco-design/web-vue', () => ({
  Message: {
    error: mocks.messageError,
    success: mocks.messageSuccess,
    warning: mocks.modalWarning,
  },
  Modal: {
    warning: mocks.modalWarning,
  },
}))
vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params?.count !== undefined ? `${key}:${params.count}` : key,
  }),
}))

const buttonStub = {
  props: ['disabled', 'loading', 'type', 'status', 'size'],
  emits: ['click'],
  template: '<button type="button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
}
const modalStub = {
  props: ['visible', 'title', 'okLoading', 'maskClosable'],
  emits: ['ok', 'update:visible'],
  template: '<div v-if="visible" class="modal-stub"><slot /><button class="modal-ok" type="button" @click="$emit(\'ok\')">ok</button></div>',
}
const tableStub = {
  props: ['data', 'rowKey', 'rowSelection', 'selectedKeys', 'pagination', 'bordered'],
  emits: ['update:selectedKeys'],
  template: '<div class="table-stub"><slot name="empty" /><slot /></div>',
}

const mountView = (props: { embedded?: boolean } = {}) =>
  mount(ToolGovernanceView, {
    props,
    global: {
      stubs: {
        'a-button': buttonStub,
        'a-modal': modalStub,
        'a-form': { template: '<form><slot /></form>' },
        'a-form-item': { props: ['label'], template: '<label class="form-item"><span class="form-label">{{ label }}</span><slot /></label>' },
        'a-input': { template: '<input />' },
        'a-input-number': { template: '<input type="number" />' },
        'a-select': { props: ['modelValue', 'multiple', 'allowSearch', 'allowCreate'], template: '<select><slot /></select>' },
        'a-option': { props: ['value'], template: '<option :value="value"><slot /></option>' },
        'a-switch': { props: ['modelValue'], template: '<button type="button" class="switch" />' },
        'a-spin': { template: '<div><slot /></div>' },
        'a-table': tableStub,
        'a-table-column': { template: '<div><slot name="cell" :record="{}" /></div>' },
        'a-tag': { template: '<span class="tag"><slot /></span>' },
        'a-tooltip': { template: '<span><slot /></span>' },
        'a-space': { template: '<span><slot /></span>' },
        'a-divider': { template: '<div class="divider"><slot /></div>' },
        AppPagination: true,
        GovernanceModeBanner: true,
      },
    },
  })

describe('ToolGovernanceView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    useAdminStore().update({
      id: 'admin-1',
      username: 'admin',
      email: '',
      name: 'Root',
      avatar: '',
      status: 'active',
      roles: ['super_admin'],
      permissions: ['tool_governance:read', 'tool_governance:manage'],
    })
    mocks.listToolPolicies.mockResolvedValue({
      data: { list: [], paginator: { total_record: 0, total_page: 0, current_page: 1, page_size: 20 } },
    })
    mocks.getToolGovernanceStats.mockResolvedValue({
      data: {
        total: 0,
        enabled: 0,
        disabled: 0,
        enabled_rate: 0,
        risk_distribution: {},
        source_distribution: {},
      },
    })
    mocks.getApprovalInsights.mockResolvedValue({
      data: { proposals: [], circuit_breakers: [], stats: {} },
    })
    mocks.listSubPoolDefinitions.mockResolvedValue({
      data: { list: [{ id: 'p1', pool_type: 'agent', name: 'general', label: 'General', enabled: true }] },
    })
    mocks.createToolPolicy.mockResolvedValue({})
  })

  it('shows the observe-only hint in both standalone and embedded modes', async () => {
    const wrapper = mountView({ embedded: true })
    await flushPromises()

    expect(wrapper.text()).toContain('当前治理模式为 observe-only')
    expect(wrapper.text()).not.toContain('按工具配置启用状态、风险等级')
  })

  it('loads enabled Agent pools for the allowed-pools selector', async () => {
    mountView()
    await flushPromises()

    expect(mocks.listSubPoolDefinitions).toHaveBeenCalledWith(
      expect.objectContaining({ pool_type: 'agent', enabled: true }),
    )
  })

  it('creates a policy that requires confirmation by default', async () => {
    const wrapper = mountView()
    await flushPromises()

    const createButton = wrapper.findAll('button').find((button) => button.text() === '新建策略')
    expect(createButton).toBeTruthy()
    await createButton!.trigger('click')
    await flushPromises()

    const labelText = wrapper.find('.modal-stub').text()
    expect(labelText).toContain('需要人工确认')
    expect(labelText).toContain('命中该策略的调用需要人工确认')

    await wrapper.find('.modal-ok').trigger('click')
    await flushPromises()

    expect(mocks.createToolPolicy).toHaveBeenCalledWith(
      expect.objectContaining({ require_confirmation: true, allowed_pools: [] }),
    )
  })
})
