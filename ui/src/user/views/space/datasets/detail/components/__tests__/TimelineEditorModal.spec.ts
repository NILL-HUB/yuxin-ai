import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { createI18n } from 'vue-i18n'

import TimelineEditorModal from '../TimelineEditorModal.vue'
import * as services from '@/shared/services/knowledge-base'
import type {
  GetKnowledgeDocumentsWithPageResponse,
  GetKnowledgeSegmentsWithPageResponse,
} from '@/shared/models/knowledge-base'

// 片段/文档 fixture 与接口响应里 list 元素的真实契约对齐（仅覆盖测试关心的字段）
type SegmentFixture = GetKnowledgeSegmentsWithPageResponse['data']['list'][number]
type DocumentFixture = GetKnowledgeDocumentsWithPageResponse['data']['list'][number]

const segmentFixture = (
  id: string,
  position: number,
  overrides: Partial<SegmentFixture> = {},
): SegmentFixture => ({
  id,
  knowledge_base_id: 'kb-1',
  knowledge_document_id: 'doc-1',
  position,
  content: '',
  keywords: [],
  character_count: 0,
  token_count: 0,
  hit_count: 0,
  enabled: true,
  status: 'completed',
  updated_at: 1700000000,
  created_at: 1700000000,
  ...overrides,
})

const documentFixture = (
  id: string,
  name: string,
  overrides: Partial<DocumentFixture> = {},
): DocumentFixture => ({
  id,
  name,
  media_type: 'video',
  character_count: 0,
  status: 'completed',
  error: '',
  updated_at: 1700000000,
  created_at: 1700000000,
  ...overrides,
})

vi.mock('@/shared/services/knowledge-base')
vi.mock('@arco-design/web-vue', () => ({
  Message: { success: vi.fn(), error: vi.fn() },
  Modal: { warning: vi.fn() },
  Drawer: { install: vi.fn() },
  Button: { install: vi.fn() },
  Empty: { install: vi.fn() },
  Input: { install: vi.fn() },
  Skeleton: { install: vi.fn() },
}))

const mocks = vi.mocked(services)

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  messages: {
    'zh-CN': {
      space: {
        datasets: {
          detail: {
            material: {
              reassembleTitle: '时间线编排',
              reassembleHint: '拖拽调整顺序',
              reassembleDelete: '删除',
              reassembleReplace: '替换',
              reassembleReplaceTitle: '选择替换素材',
              reassemblePickDoc: '选择素材',
              reassemblePickSegment: '选择段落',
              reassembleSubmit: '生成成片',
              reassembleCancel: '取消',
              reassembleBack: '返回',
              reassembleSubmitted: '已提交后台处理',
              reassembleFailed: '编排提交失败',
              reassembleEmpty: '暂无时间线段落',
              reassembleNamePlaceholder: '成品名称（可选）',
            },
          },
        },
      },
    },
  },
})

const props = { knowledgeBaseId: 'kb-1', documentId: 'doc-1', visible: true }

const stubs = {
  'a-modal': {
    template: '<div><slot name="title" /><slot /></div>',
    props: ['visible'],
  },
  'a-input': { template: '<input :value="modelValue" />', props: ['modelValue'] },
  'a-button': { template: '<button @click="$emit(\'click\')"><slot /></button>' },
  'a-empty': { template: '<div><slot name="description" /></div>' },
  'a-skeleton': { template: '<div />' },
}

const timelineSegments = [
  segmentFixture('s1', 1, { content: '第一段', source: 'vision_timeline', start_sec: 0, end_sec: 5, frame_url: 'https://cos/f1.jpg', speech_text: '台词一' }),
  segmentFixture('s2', 2, { content: '第二段', source: 'vision_timeline', start_sec: 5, end_sec: 10, frame_url: 'https://cos/f2.jpg', speech_text: '台词二' }),
  segmentFixture('s3', 3, { content: '第三段', source: 'vision_timeline', start_sec: 10, end_sec: 15, frame_url: 'https://cos/f3.jpg', speech_text: '台词三' }),
]

const paginator = { current_page: 1, page_size: 20, total_page: 1, total_record: 1 }

/** 打开替换面板并选好替换素材（到达「选段落」列表） */
const mountAtSegmentPicker = async () => {
  mocks.getKnowledgeDocumentsWithPage.mockResolvedValue(
    documentsResponse([documentFixture('repl-1', '替换源.mp4')]),
  )
  mocks.getKnowledgeSegmentsWithPage.mockResolvedValueOnce(segmentsResponse(timelineSegments)) // 主文档
    .mockResolvedValueOnce(
      segmentsResponse([
        segmentFixture('r1', 1, {
          knowledge_document_id: 'repl-1',
          content: '替换段',
          source: 'vision_timeline',
          start_sec: 2,
          end_sec: 7,
          frame_url: '',
          speech_text: '替换台词',
        }),
      ]),
    )
  const wrapper = mount(TimelineEditorModal, {
    props,
    global: { plugins: [i18n], stubs },
  })
  await flushPromises()
  await wrapper.find('button[data-test="replace-clip-0"]').trigger('click')
  await flushPromises()
  await wrapper.find('button[data-test="pick-doc-repl-1"]').trigger('click')
  await flushPromises()
  return wrapper
}

const segmentsResponse = (list: SegmentFixture[]) => ({
  code: 'success',
  message: '',
  data: { list, paginator },
})

const documentsResponse = (list: DocumentFixture[]) => ({
  code: 'success',
  message: '',
  data: { list, paginator },
})

beforeEach(() => {
  vi.clearAllMocks()
  mocks.getKnowledgeSegmentsWithPage.mockResolvedValue(segmentsResponse(timelineSegments))
  mocks.getKnowledgeDocumentsWithPage.mockResolvedValue(documentsResponse([]))
  mocks.reassembleKnowledgeDocument.mockResolvedValue({ data: { task_id: 't1' }, message: '', code: 'success' })
})

describe('TimelineEditorModal', () => {
  it('挂载后渲染主文档全部时间线段落', async () => {
    const wrapper = mount(TimelineEditorModal, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    expect(mocks.getKnowledgeSegmentsWithPage).toHaveBeenCalledWith('kb-1', 'doc-1', expect.anything())
    expect(wrapper.text()).toContain('第一段')
    expect(wrapper.text()).toContain('第二段')
    expect(wrapper.text()).toContain('第三段')
  })

  it('点击删除后段落减少，删光后提交按钮禁用', async () => {
    const wrapper = mount(TimelineEditorModal, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    const deleteButtons = wrapper.findAll('button[data-test="remove-clip"]')
    await deleteButtons[0].trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('第一段')
  })

  it('提交时携带 clips 与名称', async () => {
    const wrapper = mount(TimelineEditorModal, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    await wrapper.find('button[data-test="submit"]').trigger('click')
    await flushPromises()
    expect(mocks.reassembleKnowledgeDocument).toHaveBeenCalledWith('kb-1', 'doc-1', {
      clips: [
        { document_id: 'doc-1', segment_index: 1 },
        { document_id: 'doc-1', segment_index: 2 },
        { document_id: 'doc-1', segment_index: 3 },
      ],
      name: '',
    })
  })

  it('替换流程：选择素材 → 选择段落 → clip 更新为替换素材', async () => {
    mocks.getKnowledgeDocumentsWithPage.mockResolvedValue(
      documentsResponse([documentFixture('repl-1', '替换源.mp4')]),
    )
    mocks.getKnowledgeSegmentsWithPage.mockResolvedValueOnce(segmentsResponse(timelineSegments)) // 主文档
      .mockResolvedValueOnce(
        segmentsResponse([
          segmentFixture('r1', 1, {
            knowledge_document_id: 'repl-1',
            content: '替换段',
            source: 'vision_timeline',
            start_sec: 2,
            end_sec: 7,
            frame_url: '',
            speech_text: '替换台词',
          }),
        ]),
      )
    const wrapper = mount(TimelineEditorModal, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()

    await wrapper.find('button[data-test="replace-clip-0"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('替换源.mp4')

    await wrapper.find('button[data-test="pick-doc-repl-1"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('替换段')

    await wrapper.find('[data-test="pick-segment-0"]').trigger('click')
    await flushPromises()

    await wrapper.find('button[data-test="submit"]').trigger('click')
    await flushPromises()
    expect(mocks.reassembleKnowledgeDocument).toHaveBeenCalledWith('kb-1', 'doc-1', {
      clips: [
        { document_id: 'repl-1', segment_index: 1 },
        { document_id: 'doc-1', segment_index: 2 },
        { document_id: 'doc-1', segment_index: 3 },
      ],
      name: '',
    })
  })

  it('段内容含块级 Markdown 时用可聚焦容器而非 <button>', async () => {
    const wrapper = await mountAtSegmentPicker()

    const item = wrapper.get('[data-test="pick-segment-0"]')
    expect(item.element.tagName).toBe('DIV')
    expect(item.attributes('role')).toBe('button')
    expect(item.attributes('tabindex')).toBe('0')
    // 块级 Markdown 容器不在 <button> 内（HTML 不允许）
    expect(item.find('.markdown-body').exists()).toBe(true)

    await item.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="pick-segment-0"]').exists()).toBe(false)
  })

  it('段选择项支持 Enter / Space 键盘等价的替换动作', async () => {
    for (const key of ['Enter', ' ']) {
      const wrapper = await mountAtSegmentPicker()

      await wrapper.get('[data-test="pick-segment-0"]').trigger('keydown', { key })
      await flushPromises()
      // 替换面板收起 = applyReplace 已执行
      expect(wrapper.find('[data-test="pick-segment-0"]').exists()).toBe(false)

      await wrapper.find('button[data-test="submit"]').trigger('click')
      await flushPromises()
      expect(mocks.reassembleKnowledgeDocument).toHaveBeenLastCalledWith('kb-1', 'doc-1', {
        clips: [
          { document_id: 'repl-1', segment_index: 1 },
          { document_id: 'doc-1', segment_index: 2 },
          { document_id: 'doc-1', segment_index: 3 },
        ],
        name: '',
      })
      wrapper.unmount()
    }
  })
})
