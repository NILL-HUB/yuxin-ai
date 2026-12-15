import { describe, expect, it, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

const mocks = vi.hoisted(() => ({
  getKnowledgeDocumentsWithPage: vi.fn(),
  listKnowledgeImageGroups: vi.fn(),
}))
vi.mock('@/shared/services/knowledge-base', () => ({
  getKnowledgeDocumentsWithPage: mocks.getKnowledgeDocumentsWithPage,
  listKnowledgeImageGroups: mocks.listKnowledgeImageGroups,
}))
vi.mock('@arco-design/web-vue', () => ({
  Message: { error: vi.fn() },
  Form: {},
  Modal: {},
}))

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  messages: {
    'zh-CN': {
      space: {
        datasets: {
          documents: {
            statuses: {
              completed: '已完成',
              error: '处理失败',
              waiting: '待处理',
              parsing: '解析中',
              splitting: '切分中',
              indexing: '索引中',
            },
          },
          detail: {
            material: {
              gridView: '网格',
              tableView: '表格',
              empty: '暂无素材',
              searchPlaceholder: '搜索素材',
              videoBadge: '视频',
              filterStatusPlaceholder: '按状态筛选',
              filterMediaTypePlaceholder: '按类型筛选',
              filterImageGroupPlaceholder: '按图片组筛选',
              mediaTypes: { document: '文档', image: '图片', video: '视频', audio: '音频' },
            },
          },
        },
      },
    },
    'en-US': {
      space: {
        datasets: {
          documents: {
            statuses: {
              completed: 'Completed',
              error: 'Failed',
              waiting: 'Waiting',
              parsing: 'Parsing',
              splitting: 'Splitting',
              indexing: 'Indexing',
            },
          },
          detail: {
            material: {
              gridView: 'Grid',
              tableView: 'Table',
              empty: 'No materials',
              searchPlaceholder: 'Search materials',
              videoBadge: 'Video',
              filterStatusPlaceholder: 'Filter by status',
              filterMediaTypePlaceholder: 'Filter by type',
              filterImageGroupPlaceholder: 'Filter by image group',
              mediaTypes: { document: 'Document', image: 'Image', video: 'Video', audio: 'Audio' },
            },
          },
        },
      },
    },
  },
})

const stubs = {
  'a-empty': { template: '<div><slot name="description" /></div>' },
  'a-input': {
    props: ['modelValue', 'placeholder'],
    emits: ['update:modelValue'],
    template:
      '<input :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" />',
  },
  'a-select': {
    props: ['modelValue', 'placeholder'],
    emits: ['update:modelValue'],
    template:
      '<select :data-placeholder="placeholder" :value="modelValue" @change="$emit(\'update:modelValue\', $event.target.value)"><slot /></select>',
  },
  'a-option': {
    props: ['value'],
    template: '<option :value="value"><slot /></option>',
  },
}

import MaterialGrid from '@/user/views/space/datasets/detail/components/MaterialGrid.vue'

describe('MaterialGrid', () => {
  beforeEach(() => {
    mocks.getKnowledgeDocumentsWithPage.mockReset()
    mocks.listKnowledgeImageGroups.mockReset()
    mocks.listKnowledgeImageGroups.mockResolvedValue({ data: [] })
  })

  it('挂载后按当前分区拉取素材并以网格渲染', async () => {
    mocks.getKnowledgeDocumentsWithPage.mockResolvedValue({
      data: {
        list: [
          {
            id: 'd1',
            name: 'demo.mp4',
            media_type: 'video',
            status: 'completed',
            character_count: 120,
            created_at: 1700000000,
          },
        ],
        paginator: { current_page: 1, page_size: 20, total_page: 1, total_record: 1 },
      },
    })
    const wrapper = mount(MaterialGrid, {
      props: { knowledgeBaseId: 'kb-1', partitionId: '' },
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    expect(mocks.getKnowledgeDocumentsWithPage).toHaveBeenCalledWith(
      'kb-1',
      expect.objectContaining({ partition_id: undefined }),
    )
    expect(wrapper.text()).toContain('demo.mp4')
    expect(wrapper.text()).toContain('表格')
  })

  it('分区变化时重新拉取并携带 partition_id', async () => {
    mocks.getKnowledgeDocumentsWithPage.mockResolvedValue({
      data: { list: [], paginator: { current_page: 1, page_size: 20, total_page: 1, total_record: 0 } },
    })
    const wrapper = mount(MaterialGrid, {
      props: { knowledgeBaseId: 'kb-1', partitionId: '' },
      global: { plugins: [i18n], stubs },
    })
    await wrapper.setProps({ partitionId: 'p-key' })
    await flushPromises()
    expect(mocks.getKnowledgeDocumentsWithPage).toHaveBeenLastCalledWith(
      'kb-1',
      expect.objectContaining({ partition_id: 'p-key' }),
    )
  })

  it('视频素材带 frame_url 时渲染帧缩略图而非图标', async () => {
    mocks.getKnowledgeDocumentsWithPage.mockResolvedValue({
      data: {
        list: [
          {
            id: 'd1',
            name: 'demo.mp4',
            media_type: 'video',
            frame_url: 'https://cos/frame.jpg',
            status: 'completed',
            character_count: 120,
            created_at: 1700000000,
          },
        ],
        paginator: { current_page: 1, page_size: 20, total_page: 1, total_record: 1 },
      },
    })
    const wrapper = mount(MaterialGrid, {
      props: { knowledgeBaseId: 'kb-1', partitionId: '' },
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    expect(wrapper.find('img').attributes('src')).toBe('https://cos/frame.jpg')
  })

  it('处理中的素材会自动轮询刷新，完成后停止轮询', async () => {
    vi.useFakeTimers()
    try {
      const processing = {
        data: {
          list: [
            {
              id: 'd1',
              name: 'demo.mp4',
              media_type: 'video',
              status: 'parsing',
              character_count: 0,
              created_at: 1700000000,
            },
          ],
          paginator: { current_page: 1, page_size: 20, total_page: 1, total_record: 1 },
        },
      }
      const done = {
        data: {
          list: [
            {
              id: 'd1',
              name: 'demo.mp4',
              media_type: 'video',
              status: 'completed',
              character_count: 120,
              created_at: 1700000000,
            },
          ],
          paginator: { current_page: 1, page_size: 20, total_page: 1, total_record: 1 },
        },
      }
      mocks.getKnowledgeDocumentsWithPage
        .mockResolvedValueOnce(processing)
        .mockResolvedValue(done)
      const wrapper = mount(MaterialGrid, {
        props: { knowledgeBaseId: 'kb-1', partitionId: '' },
        global: { plugins: [i18n], stubs },
      })
      await vi.advanceTimersByTimeAsync(0)
      await flushPromises()
      expect(mocks.getKnowledgeDocumentsWithPage).toHaveBeenCalledTimes(1)

      await vi.advanceTimersByTimeAsync(3100)
      await flushPromises()
      expect(mocks.getKnowledgeDocumentsWithPage).toHaveBeenCalledTimes(2)

      await vi.advanceTimersByTimeAsync(6100)
      await flushPromises()
      expect(mocks.getKnowledgeDocumentsWithPage).toHaveBeenCalledTimes(2)
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('按状态与媒体类型筛选时携带 status / media_type 重新请求', async () => {
    mocks.getKnowledgeDocumentsWithPage.mockResolvedValue({
      data: { list: [], paginator: { current_page: 1, page_size: 20, total_page: 0, total_record: 0 } },
    })
    const wrapper = mount(MaterialGrid, {
      props: { knowledgeBaseId: 'kb-1', partitionId: '' },
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()

    await wrapper.find('select[data-placeholder="按状态筛选"]').setValue('completed')
    await flushPromises()
    expect(mocks.getKnowledgeDocumentsWithPage).toHaveBeenLastCalledWith(
      'kb-1',
      expect.objectContaining({ status: 'completed' }),
    )

    await wrapper.find('select[data-placeholder="按类型筛选"]').setValue('video')
    await flushPromises()
    expect(mocks.getKnowledgeDocumentsWithPage).toHaveBeenLastCalledWith(
      'kb-1',
      expect.objectContaining({ status: 'completed', media_type: 'video' }),
    )
  })

  it('存在图片组时可按图片组筛选并携带 image_group_id 请求', async () => {
    mocks.listKnowledgeImageGroups.mockResolvedValue({
      data: [{ id: 'g1', name: '产品图集', item_count: 2 }],
    })
    mocks.getKnowledgeDocumentsWithPage.mockResolvedValue({
      data: { list: [], paginator: { current_page: 1, page_size: 20, total_page: 0, total_record: 0 } },
    })
    const wrapper = mount(MaterialGrid, {
      props: { knowledgeBaseId: 'kb-1', partitionId: '' },
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()

    await wrapper.find('select[data-placeholder="按图片组筛选"]').setValue('g1')
    await flushPromises()
    expect(mocks.getKnowledgeDocumentsWithPage).toHaveBeenLastCalledWith(
      'kb-1',
      expect.objectContaining({ image_group_id: 'g1' }),
    )
  })
})
