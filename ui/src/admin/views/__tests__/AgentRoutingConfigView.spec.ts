import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import AgentRoutingConfigView from '@/admin/views/AgentRoutingConfigView.vue'
import { useAdminStore } from '@/shared/stores/admin'

const mocks = vi.hoisted(() => ({
  listAdminApps: vi.fn(),
  updateAdminAppMetadata: vi.fn(),
  listSubPoolDefinitions: vi.fn(),
  messageError: vi.fn(),
  messageSuccess: vi.fn(),
}))

vi.mock('@/shared/services/admin-apps', () => ({
  listAdminApps: mocks.listAdminApps,
  updateAdminAppMetadata: mocks.updateAdminAppMetadata,
}))
vi.mock('@/shared/services/sub-pool-definition', () => ({
  listSubPoolDefinitions: mocks.listSubPoolDefinitions,
}))
vi.mock('@arco-design/web-vue', () => ({
  Message: {
    error: mocks.messageError,
    success: mocks.messageSuccess,
  },
}))
vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params?.name ? `${key}:${params.name}` : key,
  }),
}))

const buttonStub = {
  props: ['disabled', 'title', 'loading'],
  emits: ['click'],
  template: '<button type="button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
}
const modalStub = {
  props: ['visible', 'title', 'okLoading', 'maskClosable'],
  emits: ['ok', 'update:visible'],
  template: '<div v-if="visible" class="modal-stub"><slot /><button class="modal-ok" type="button" @click="$emit(\'ok\')">ok</button></div>',
}
const selectStub = {
  props: ['modelValue', 'multiple', 'allowSearch', 'allowCreate'],
  emits: ['update:modelValue'],
  template: '<select multiple><slot /></select>',
}

const mountView = () =>
  mount(AgentRoutingConfigView, {
    global: {
      stubs: {
        'a-button': buttonStub,
        'a-modal': modalStub,
        'a-form': { template: '<form><slot /></form>' },
        'a-form-item': { template: '<label><slot /></label>' },
        'a-input': { template: '<input />' },
        'a-select': selectStub,
        'a-option': { props: ['value'], template: '<option :value="value"><slot /></option>' },
        'a-tag': { template: '<span class="tag"><slot /></span>' },
        'a-input-number': { template: '<input type="number" />' },
        'a-checkbox': { template: '<label><slot /></label>' },
        AppPagination: true,
      },
    },
  })

const agentMetadata = {
  primary_pool: 'general',
  secondary_pools: [],
  capabilities: ['qa'],
  task_types: ['qa'],
  input_modalities: ['text'],
  output_modalities: ['text'],
  risk_level: 'safe',
  model_tier: 'standard',
  model_id: 'deepseek-chat',
  key_policy: 'default',
  cost_level: 'medium',
  routing_priority: 50,
  allowed_tool_categories: [],
  quality_score: 0.9,
  success_rate: 0.99,
  latency_p95: 800,
  max_context_tokens: 32000,
  enabled: true,
}

describe('AgentRoutingConfigView', () => {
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
      permissions: ['agent_pool:read', 'agent_pool:manage'],
    })
    mocks.listAdminApps.mockResolvedValue({
      list: [
        {
          id: 'app-1',
          name: 'Research Agent',
          status: 'published',
          is_public: true,
          agent_metadata: agentMetadata,
        },
      ],
      paginator: { total_record: 1, total_page: 1, current_page: 1, page_size: 20 },
    })
    mocks.listSubPoolDefinitions.mockResolvedValue({
      data: {
        list: [
          { id: 'p1', pool_type: 'agent', name: 'general', label: 'General Pool', enabled: true },
          { id: 'p2', pool_type: 'agent', name: 'legacy', label: 'Legacy Pool', enabled: false },
        ],
        paginator: { total_record: 2 },
      },
    })
    mocks.updateAdminAppMetadata.mockResolvedValue({})
  })

  it('renders app routing rows with pool labels', async () => {
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.text()).toContain('Research Agent')
    expect(wrapper.text()).toContain('General Pool')
    expect(mocks.listSubPoolDefinitions).toHaveBeenCalledWith(
      expect.objectContaining({ pool_type: 'agent' }),
    )
  })

  it('merges edited routing fields into existing app metadata', async () => {
    const wrapper = mountView()
    await flushPromises()

    const editButton = wrapper.findAll('button').find((button) => button.text().includes('edit'))
    expect(editButton).toBeTruthy()
    await editButton!.trigger('click')

    expect(wrapper.find('.modal-stub').exists()).toBe(true)
    await wrapper.find('.modal-ok').trigger('click')
    await flushPromises()

    expect(mocks.updateAdminAppMetadata).toHaveBeenCalledWith(
      'app-1',
      expect.objectContaining({
        primary_pool: 'general',
        capabilities: ['qa'],
        task_types: ['qa'],
        risk_level: 'safe',
        cost_level: 'medium',
        routing_priority: 50,
        enabled: true,
        model_tier: 'standard',
        model_id: 'deepseek-chat',
      }),
    )
  })

  it('does not show the edit action without manage permission', async () => {
    useAdminStore().update({
      id: 'admin-2',
      username: 'viewer',
      email: '',
      name: 'Viewer',
      avatar: '',
      status: 'active',
      roles: ['viewer'],
      permissions: ['agent_pool:read'],
    })
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.text()).not.toContain('admin.poolGovernance.agentRouting.edit')
  })
})
