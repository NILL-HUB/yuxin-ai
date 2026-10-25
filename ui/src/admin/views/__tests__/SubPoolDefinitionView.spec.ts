import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import SubPoolDefinitionView from '@/admin/views/sub-pool-definition/index.vue'

const mocks = vi.hoisted(() => ({
  listSubPoolDefinitions: vi.fn(),
  createSubPoolDefinition: vi.fn(),
  updateSubPoolDefinition: vi.fn(),
  deleteSubPoolDefinition: vi.fn(),
  setSubPoolDefinitionStatus: vi.fn(),
  messageError: vi.fn(),
  messageSuccess: vi.fn(),
  messageWarning: vi.fn(),
}))

vi.mock('@/shared/services/sub-pool-definition', () => ({
  listSubPoolDefinitions: mocks.listSubPoolDefinitions,
  createSubPoolDefinition: mocks.createSubPoolDefinition,
  updateSubPoolDefinition: mocks.updateSubPoolDefinition,
  deleteSubPoolDefinition: mocks.deleteSubPoolDefinition,
  setSubPoolDefinitionStatus: mocks.setSubPoolDefinitionStatus,
}))
vi.mock('@arco-design/web-vue', () => ({
  Message: {
    error: mocks.messageError,
    success: mocks.messageSuccess,
    warning: mocks.messageWarning,
  },
}))
vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
  }),
}))

const buttonStub = {
  props: ['disabled', 'status', 'loading', 'size', 'type'],
  emits: ['click'],
  template: '<button type="button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
}
const modalStub = {
  props: ['visible', 'title', 'okLoading', 'maskClosable'],
  emits: ['ok', 'update:visible'],
  template: '<div v-if="visible" class="modal-stub"><slot /></div>',
}

const mountView = (props: { embedded?: boolean } = {}) =>
  mount(SubPoolDefinitionView, {
    props,
    global: {
      stubs: {
        'a-button': buttonStub,
        'a-modal': modalStub,
        'a-form': { template: '<form><slot /></form>' },
        'a-form-item': { props: ['label', 'field'], template: '<label class="form-item"><span class="form-label">{{ label }}</span><slot /></label>' },
        'a-select': { props: ['modelValue', 'options', 'disabled'], template: '<select><slot /><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select>' },
        'a-option': { props: ['value'], template: '<option :value="value"><slot /></option>' },
        'a-input': { template: '<input />' },
        'a-input-tag': { template: '<input />' },
        'a-input-number': { template: '<input type="number" />' },
        'a-textarea': { template: '<textarea />' },
        'a-switch': { template: '<button type="button" />' },
        'a-spin': { template: '<div><slot /></div>' },
        'a-empty': { props: ['description'], template: '<div class="empty">{{ description }}</div>' },
        'a-tag': { template: '<span class="tag"><slot /></span>' },
        'a-tooltip': { template: '<span><slot /></span>' },
        'a-space': { template: '<span><slot /></span>' },
        'a-alert': { template: '<div class="alert"><slot /></div>' },
        'icon-plus': true,
        AppPagination: true,
      },
    },
  })

const toolPool = {
  id: 'pool-1',
  pool_type: 'tool',
  name: 'builtin',
  label: '内置工具',
  description: '系统内置工具池',
  visible_to_user: true,
  default_capabilities: [],
  task_keywords: [],
  sort_order: 1,
  is_system: false,
  enabled: true,
}

describe('SubPoolDefinitionView', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.listSubPoolDefinitions.mockResolvedValue({
      data: {
        list: [toolPool],
        paginator: { total_record: 1, current_page: 1, page_size: 20, total_page: 1 },
      },
    })
  })

  it('hides the page header when embedded in the governance center', async () => {
    const wrapper = mountView({ embedded: true })
    await flushPromises()

    expect(wrapper.text()).not.toContain('admin.agentPool.subPoolTitle')
    expect(wrapper.text()).toContain('admin.agentPool.subPoolCreate')
  })

  it('hides Agent-only fields when editing a tool pool', async () => {
    const wrapper = mountView()
    await flushPromises()

    const editButton = wrapper.findAll('button').find((button) => button.text() === 'admin.agentPool.subPoolEdit')
    expect(editButton).toBeTruthy()
    await editButton!.trigger('click')

    expect(wrapper.find('.modal-stub').exists()).toBe(true)
    const modalText = wrapper.find('.modal-stub').text()
    expect(modalText).toContain('admin.agentPool.subPoolToolFieldHint')
    expect(modalText).not.toContain('admin.agentPool.subPoolCapabilities')
    expect(modalText).not.toContain('admin.agentPool.subPoolKeywords')
    expect(modalText).not.toContain('admin.agentPool.subPoolVisible')
  })
})
