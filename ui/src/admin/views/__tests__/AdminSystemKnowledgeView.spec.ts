import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const permissionsRef = vi.hoisted(() => ({ current: [] as string[] }))

const mocks = vi.hoisted(() => ({
  listSystemKnowledge: vi.fn(),
  getStorageUsageSummary: vi.fn(),
  listPromptTemplates: vi.fn(),
  getPromptTemplate: vi.fn(),
  updatePromptTemplate: vi.fn(),
  resetPromptTemplate: vi.fn(),
  del: vi.fn(),
}))

vi.mock('@/shared/services/admin-system-knowledge', () => ({
  listSystemKnowledge: mocks.listSystemKnowledge,
  createSystemKnowledge: vi.fn(),
  updateSystemKnowledge: vi.fn(),
  deleteSystemKnowledge: vi.fn(),
  getAdminKnowledgeDocument: vi.fn(),
  listAdminKnowledgeDocuments: vi.fn(),
  uploadAdminKnowledgeDocument: vi.fn(),
  deleteAdminKnowledgeDocument: vi.fn(),
  createAdminTextDocument: vi.fn(),
  updateAdminTextDocument: vi.fn(),
  listAdminDocumentSegments: vi.fn(),
  hitTestAdminKnowledge: vi.fn(),
}))
vi.mock('@/admin/services/admin-storage', () => ({
  getStorageUsageSummary: mocks.getStorageUsageSummary,
}))
vi.mock('@/admin/services/admin-prompt-template', () => ({
  listPromptTemplates: mocks.listPromptTemplates,
  getPromptTemplate: mocks.getPromptTemplate,
  updatePromptTemplate: mocks.updatePromptTemplate,
  resetPromptTemplate: mocks.resetPromptTemplate,
}))
vi.mock('@/shared/utils/request', () => ({ del: mocks.del }))
vi.mock('@/shared/stores/admin', () => ({
  useAdminStore: () => ({
    hasPermission: (permission: string) => permissionsRef.current.includes(permission),
  }),
}))
vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))
vi.mock('@/shared/utils/error', () => ({
  getErrorMessage: (_e: unknown, fallback: string) => fallback,
}))
vi.mock('@arco-design/web-vue', () => ({
  Message: { error: vi.fn(), success: vi.fn(), warning: vi.fn() },
}))

const passthrough = { template: '<div><slot /></div>' }
const stubs = {
  'a-tab-pane': passthrough,
  'a-tabs': passthrough,
  'a-card': passthrough,
  'a-row': passthrough,
  'a-col': passthrough,
  'a-space': passthrough,
  'a-form': passthrough,
  'a-form-item': passthrough,
  'a-modal': { template: '<div v-if="visible"><slot /></div>', props: ['visible'] },
  'a-table': passthrough,
  'a-table-column': passthrough,
  'a-upload': passthrough,
  'a-tooltip': passthrough,
  'a-popconfirm': passthrough,
  'a-select': passthrough,
  'a-option': passthrough,
  'a-input': { props: ['modelValue'], template: '<input :value="modelValue" />' },
  'a-button': {
    emits: ['click'],
    template: '<button type="button" @click="$emit(\'click\')"><slot /></button>',
  },
  'a-tag': passthrough,
  'a-switch': {
    props: ['modelValue'],
    emits: ['change'],
    template: '<button type="button" data-test="switch" @click="$emit(\'change\', !modelValue)" />',
  },
  'a-drawer': passthrough,
  'a-radio-group': passthrough,
  'a-radio': passthrough,
  'a-skeleton-line': passthrough,
  'card-grid-skeleton': { template: '<div data-test="skeleton" />' },
  AdminStorageSectionCard: { template: '<div data-test="storage-card" />' },
  ResourceCardDescription: { template: '<div />' },
  RecycleBinDeleteModal: { template: '<div />' },
  AppPagination: { template: '<div />' },
}

import AdminSystemKnowledgeView from '@/admin/views/AdminSystemKnowledgeView.vue'

const mountView = async () => {
  const wrapper = mount(AdminSystemKnowledgeView, {
    global: { stubs },
    attachTo: document.body,
  })
  await flushPromises()
  return wrapper
}

describe('AdminSystemKnowledgeView 权限显隐', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    permissionsRef.current = []
    mocks.listSystemKnowledge.mockResolvedValue({
      items: [
        {
          id: 'kb-1',
          name: '系统库',
          description: '',
          enabled: true,
          visibility_scope: 'internal',
          created_at: 0,
          updated_at: 0,
        },
      ],
      page: 1,
      page_size: 20,
      total_page: 1,
      total_record: 1,
    })
    mocks.getStorageUsageSummary.mockResolvedValue({
      data: { cloud: { knowledge_bytes: 0, knowledge_count: 0 }, total_bytes: 0 },
    })
    mocks.listPromptTemplates.mockResolvedValue({
      items: [
        {
          prompt_key: 'yaml_prompt',
          name: 'YAML',
          category: 'general',
          description: '',
          content: '',
          variables: {},
          source: 'catalog',
          version: 1,
          enabled: true,
          deletable: true,
          updated_at: 0,
        },
        {
          prompt_key: 'table_prompt',
          name: 'Table',
          category: 'general',
          description: '',
          content: '',
          variables: {},
          source: 'catalog',
          version: 1,
          enabled: true,
          deletable: false,
          updated_at: 0,
        },
      ],
    })
  })

  it('运营管理员（仅 system_knowledge 权限）不请求存储与提示词接口、隐藏对应操作', async () => {
    permissionsRef.current = ['system_knowledge:read', 'system_knowledge:write']
    const wrapper = await mountView()

    expect(mocks.getStorageUsageSummary).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="storage-card"]').exists()).toBe(false)
    // 创建知识库按钮存在
    expect(
      wrapper.findAll('button').some((b) => b.text().includes('admin.systemKnowledge.createBtn')),
    ).toBe(true)
    // 提示词页签整块隐藏
    expect(wrapper.text()).not.toContain('admin.systemKnowledge.promptTab')
    expect(mocks.listPromptTemplates).not.toHaveBeenCalled()
  })

  it('只读观察员可见存储卡片与提示词列表，但不显示任何写操作', async () => {
    permissionsRef.current = [
      'system_knowledge:read',
      'prompt_template:read',
      'storage:read',
    ]
    const wrapper = await mountView()

    expect(mocks.getStorageUsageSummary).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-test="storage-card"]').exists()).toBe(true)
    ;(wrapper.vm as unknown as { activeTab: string }).activeTab = 'prompts'
    await flushPromises()
    expect(mocks.listPromptTemplates).toHaveBeenCalled()

    expect(
      wrapper.findAll('button').some((b) => b.text().includes('admin.systemKnowledge.createBtn')),
    ).toBe(false)
    expect(
      wrapper.findAll('button').some((b) => b.text().includes('admin.systemKnowledge.editBtn')),
    ).toBe(false)
    expect(
      wrapper
        .findAll('button')
        .some((b) => b.text().includes('admin.systemKnowledge.prompt.deleteBtn')),
    ).toBe(false)
  })

  it('具备提示词写权限但无删除权限时：可编辑/重置，不显示删除按钮', async () => {
    permissionsRef.current = [
      'system_knowledge:read',
      'prompt_template:read',
      'prompt_template:update',
    ]
    const wrapper = await mountView()
    ;(wrapper.vm as unknown as { activeTab: string }).activeTab = 'prompts'
    await flushPromises()

    const deleteButtons = wrapper
      .findAll('button')
      .filter((b) => b.text().includes('admin.systemKnowledge.prompt.deleteBtn'))
    expect(deleteButtons).toHaveLength(0)
    expect(
      wrapper.findAll('button').some((b) => b.text().includes('admin.systemKnowledge.editBtn')),
    ).toBe(true)
  })

  it('具备提示词删除权限时，仅对 deletable 条目显示删除按钮', async () => {
    permissionsRef.current = [
      'system_knowledge:read',
      'prompt_template:read',
      'prompt_template:delete',
    ]
    const wrapper = await mountView()
    ;(wrapper.vm as unknown as { activeTab: string }).activeTab = 'prompts'
    await flushPromises()

    const deleteButtons = wrapper
      .findAll('button')
      .filter((b) => b.text().includes('admin.systemKnowledge.prompt.deleteBtn'))
    expect(deleteButtons).toHaveLength(1)
  })
})
