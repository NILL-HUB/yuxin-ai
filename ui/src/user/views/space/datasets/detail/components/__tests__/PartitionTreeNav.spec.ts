import { describe, expect, it, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

const mocks = vi.hoisted(() => ({
  getPartitions: vi.fn(),
  createPartition: vi.fn(),
  deletePartition: vi.fn(),
  messageSuccess: vi.fn(),
  messageError: vi.fn(),
}))
vi.mock('@/shared/services/knowledge-base', () => ({
  getPartitions: mocks.getPartitions,
  createPartition: mocks.createPartition,
  deletePartition: mocks.deletePartition,
}))
vi.mock('@arco-design/web-vue', () => ({
  Message: { success: mocks.messageSuccess, error: mocks.messageError },
}))

const partitionMessages = {
  title: '分区导航',
  all: '全部素材',
  create: '新建分区',
  createPlaceholder: '分区名称',
  createSuccess: '分区已创建',
  createFailed: '创建分区失败',
  delete: '删除分区',
  deleteSuccess: '分区已删除',
  deleteFailed: '删除分区失败',
  deleteConfirm: '确定删除该分区？',
}

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  messages: {
    'zh-CN': { space: { datasets: { detail: { partitions: partitionMessages } } } },
    'en-US': {
      space: {
        datasets: {
          detail: {
            partitions: {
              ...partitionMessages,
              title: 'Partitions',
              all: 'All materials',
            },
          },
        },
      },
    },
  },
})

const stubs = {
  'a-input': {
    props: ['modelValue', 'placeholder'],
    emits: ['update:modelValue', 'press-enter'],
    template:
      '<input :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" @keyup.enter="$emit(\'press-enter\')" />',
  },
  'a-button': {
    emits: ['click'],
    template: '<button type="button" @click="$emit(\'click\')"><slot /></button>',
  },
  AppConfirmModal: {
    props: ['visible', 'target'],
    emits: ['confirm', 'update:visible'],
    template:
      '<button v-if="visible" type="button" data-test="confirm-delete" @click="$emit(\'confirm\')">confirm</button>',
  },
}

import PartitionTreeNav from '@/user/views/space/datasets/detail/components/PartitionTreeNav.vue'

describe('PartitionTreeNav', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.getPartitions.mockResolvedValue({ data: [] })
    mocks.createPartition.mockResolvedValue({ code: 'success', data: { id: 'p2', name: '新分区' } })
    mocks.deletePartition.mockResolvedValue({ code: 'success', data: { deleted: true } })
  })

  it('挂载后拉取分区树并渲染，含「全部素材」根节点', async () => {
    mocks.getPartitions.mockResolvedValue({
      data: [
        { id: 'p1', name: '2026-09', partition_key: '2026-09', parent_id: '', description: '', sort_order: 1 },
        { id: 'p1-1', name: 'Uploads', partition_key: '2026-09/uploads', parent_id: 'p1', description: '', sort_order: 1 },
      ],
    })
    const wrapper = mount(PartitionTreeNav, {
      props: { knowledgeBaseId: 'kb-1' },
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    expect(mocks.getPartitions).toHaveBeenCalledWith('kb-1')
    expect(wrapper.text()).toContain('全部素材')
    expect(wrapper.text()).toContain('2026-09')
  })

  it('点击根节点 emit select 事件与空分区 id', async () => {
    const wrapper = mount(PartitionTreeNav, {
      props: { knowledgeBaseId: 'kb-1' },
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    await wrapper.find('[data-test="nav-all"]').trigger('click')
    const emitted = wrapper.emitted('select')
    expect(emitted).toBeTruthy()
    expect(emitted![0][0]).toBe('')
  })

  it('点击分区节点 emit select 事件与分区 UUID', async () => {
    mocks.getPartitions.mockResolvedValue({
      data: [{ id: 'p1', name: '2026-09', partition_key: '2026-09', parent_id: '', description: '', sort_order: 1 }],
    })
    const wrapper = mount(PartitionTreeNav, {
      props: { knowledgeBaseId: 'kb-1' },
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    await wrapper.find('[data-test="nav-partition-p1"]').trigger('click')
    expect(wrapper.emitted('select')![0][0]).toBe('p1')
  })

  it('输入名称后点击新建分区会调用 createPartition 并刷新列表', async () => {
    const wrapper = mount(PartitionTreeNav, {
      props: { knowledgeBaseId: 'kb-1' },
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    await wrapper.find('input').setValue('新分区')
    const createButton = wrapper.findAll('button').find((b) => b.text().includes('新建分区'))
    expect(createButton).toBeTruthy()
    await createButton!.trigger('click')
    await flushPromises()

    expect(mocks.createPartition).toHaveBeenCalledWith('kb-1', { name: '新分区' })
    expect(mocks.getPartitions).toHaveBeenCalledTimes(2)
    expect(mocks.messageSuccess).toHaveBeenCalled()
  })

  it('点击删除并确认后调用 deletePartition 并刷新', async () => {
    mocks.getPartitions.mockResolvedValue({
      data: [{ id: 'p1', name: '2026-09', partition_key: '2026-09', parent_id: '', description: '', sort_order: 1 }],
    })
    const wrapper = mount(PartitionTreeNav, {
      props: { knowledgeBaseId: 'kb-1' },
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    await wrapper.find('button[aria-label="删除分区"]').trigger('click')
    await wrapper.find('[data-test="confirm-delete"]').trigger('click')
    await flushPromises()

    expect(mocks.deletePartition).toHaveBeenCalledWith('kb-1', 'p1')
    expect(mocks.getPartitions).toHaveBeenCalledTimes(2)
    expect(mocks.messageSuccess).toHaveBeenCalled()
  })
})
