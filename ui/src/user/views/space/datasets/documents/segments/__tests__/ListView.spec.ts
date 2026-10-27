import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  loadDocument: vi.fn(),
  loadSegments: vi.fn(),
  updateSegment: vi.fn(),
}))

const segmentContent = [
  '# 标题',
  '',
  '| 字段 | 说明 |',
  '| --- | --- |',
  '| a | 1 |',
  '',
  '```json',
  '{ "name": "demo" }',
  '```',
  '',
  '- 列表项',
  '',
  '[链接](https://example.com/docs)',
].join('\n')

vi.mock('@/user/hooks/use-knowledge-base', async () => {
  const { ref } = await import('vue')
  return {
    useGetKnowledgeDocument: () => ({
      document: ref({ name: 'demo.md', segment_count: 1 }),
      loadDocument: mocks.loadDocument,
    }),
    useGetKnowledgeSegmentsWithPage: () => ({
      loading: ref(false),
      segments: ref([
        {
          id: 'seg-1',
          position: 1,
          enabled: true,
          status: 'completed',
          content: segmentContent,
          character_count: segmentContent.length,
          hit_count: 0,
        },
      ]),
      paginator: ref({ total_page: 1, current_page: 1 }),
      loadSegments: mocks.loadSegments,
    }),
    useUpdateKnowledgeSegment: () => ({ handleUpdate: mocks.updateSegment }),
  }
})

vi.mock('@/shared/components/markdown/MarkdownContent.vue', () => ({
  default: {
    name: 'MarkdownContent',
    props: { content: { type: String, default: '' }, variant: { type: String, default: 'full' } },
    template: '<div class="markdown-stub">{{ content }}</div>',
  },
}))

vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>()
  return {
    ...actual,
    useRoute: () => ({
      params: { dataset_id: 'kb-1', document_id: 'doc-1' },
      path: '/my-knowledge/kb-1/documents/doc-1/segments',
      query: {},
    }),
    useRouter: () => ({ push: vi.fn() }),
  }
})

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) => {
      const messages: Record<string, string> = {
        'space.datasets.documents.segments.documentPrefix': 'Document /',
        'space.datasets.documents.segments.segmentCount': '1 segments',
        'space.datasets.documents.segments.lastEdited': 'last edited',
        'space.datasets.documents.segments.searchPlaceholder': 'search',
        'space.datasets.documents.segments.loading': 'loading',
        'space.datasets.documents.segments.loadedAll': 'all',
        'space.datasets.documents.segments.editBtn': 'Edit',
        'space.datasets.documents.segments.detailBtn': 'View',
        'space.datasets.documents.segments.detailTitle': `Segment #${params?.position ?? 0}`,
        'space.datasets.documents.segments.detailHint': 'view full content',
        'space.datasets.documents.segments.editTitle': 'Edit Segment',
        'space.datasets.documents.segments.editHint': 'hint',
        'space.datasets.documents.segments.contentPlaceholder': 'placeholder',
        'space.datasets.documents.segments.contentRequired': 'required',
        'space.datasets.documents.segments.editSuccess': 'ok',
        'space.datasets.documents.columns.characterCount': 'chars',
        'space.datasets.documents.columns.hitCount': 'hits',
        'space.datasets.documents.empty.segments': 'empty',
        'space.datasets.documents.statuses.enabled': 'Enabled',
        'space.datasets.documents.statuses.disabled': 'Disabled',
        'common.actions.save': 'Save',
        'common.actions.cancel': 'Cancel',
      }
      return messages[key] ?? key
    },
  }),
}))

import SegmentsListView from '@/user/views/space/datasets/documents/segments/ListView.vue'

const stubs = {
  'a-spin': { template: '<div class="spin"><slot /></div>' },
  'a-row': { template: '<div><slot /></div>' },
  'a-col': { template: '<div><slot /></div>' },
  'a-card': { template: '<div class="segment-card"><slot /></div>' },
  'a-tag': { template: '<span><slot /></span>' },
  'a-switch': { template: '<button type="button" class="switch" />' },
  'a-divider': { template: '<span />' },
  'a-button': {
    emits: ['click'],
    template: '<button type="button" @click="$emit(\'click\')"><slot /></button>',
  },
  'a-input-search': { template: '<input />' },
  'a-modal': {
    props: {
      visible: { type: Boolean, default: false },
      title: { type: String, default: '' },
    },
    template:
      '<div v-if="visible" class="modal"><div class="modal-title">{{ title }}</div><slot /></div>',
  },
  'a-textarea': { template: '<textarea />' },
  'a-empty': { template: '<div class="empty" />' },
  'a-skeleton-line': { template: '<div />' },
  'a-space': { template: '<div><slot /></div>' },
  'a-avatar': { template: '<div><slot /></div>' },
  'router-link': { template: '<a><slot /></a>' },
  'icon-left': true,
  'icon-file': true,
  'icon-bookmark': true,
  'icon-pushpin': true,
}

const mountView = () =>
  mount(SegmentsListView, {
    global: {
      stubs,
      mocks: { $t: (key: string) => key },
    },
  })

describe('segments ListView', () => {
  it('renders full markdown content in a scrollable container instead of 72px clipping', async () => {
    const wrapper = mountView()
    await flushPromises()

    const content = wrapper.find('.segment-card .markdown-stub')
    expect(content.exists()).toBe(true)
    expect(content.text()).toContain('# 标题')
    expect(content.text()).toContain('| --- |')
    expect(content.text()).toContain('```json')
    expect(content.text()).toContain('[链接](https://example.com/docs)')

    const container = content.element.parentElement as HTMLElement
    expect(container.className).toContain('max-h-[240px]')
    expect(container.className).toContain('overflow-auto')
    expect(container.className).not.toContain('overflow-hidden')
    expect(container.className).not.toContain('h-[72px]')
  })

  it('opens a detail modal with the complete segment content', async () => {
    const wrapper = mountView()
    await flushPromises()

    const viewButton = wrapper
      .findAll('.segment-card button')
      .find((button) => button.text() === 'View')
    expect(viewButton).toBeTruthy()

    await viewButton!.trigger('click')
    await flushPromises()

    const modal = wrapper.find('.modal')
    expect(modal.exists()).toBe(true)
    expect(modal.text()).toContain('Segment #1')
    expect(modal.text()).toContain('```json')
    expect(modal.text()).toContain('| 字段 | 说明 |')
  })
})
