import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  getKnowledgeBase: vi.fn(),
  getKnowledgeDocumentsWithPage: vi.fn(),
  getPartitions: vi.fn(),
  getKnowledgeBasesWithPage: vi.fn(),
  getKnowledgeSegmentsWithPage: vi.fn(),
  uploadKnowledgeDocument: vi.fn(),
  uploadFileChunked: vi.fn(),
  deleteKnowledgeDocument: vi.fn(),
  reparseKnowledgeDocument: vi.fn(),
  replace: vi.fn(),
}))
vi.mock('@/shared/services/knowledge-base', () => ({
  getKnowledgeBase: mocks.getKnowledgeBase,
  getKnowledgeDocumentsWithPage: mocks.getKnowledgeDocumentsWithPage,
  getPartitions: mocks.getPartitions,
  getKnowledgeBasesWithPage: mocks.getKnowledgeBasesWithPage,
  getKnowledgeSegmentsWithPage: mocks.getKnowledgeSegmentsWithPage,
  uploadKnowledgeDocument: mocks.uploadKnowledgeDocument,
  deleteKnowledgeDocument: mocks.deleteKnowledgeDocument,
  reparseKnowledgeDocument: mocks.reparseKnowledgeDocument,
}))
vi.mock('@/shared/services/chunked-upload', () => ({
  SINGLE_UPLOAD_THRESHOLD: 5 * 1024 * 1024,
  uploadFileChunked: mocks.uploadFileChunked,
}))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { dataset_id: 'kb-1' }, query: {} }),
  useRouter: () => ({ push: vi.fn(), replace: mocks.replace, back: vi.fn() }),
}))
vi.mock('@arco-design/web-vue', () => ({
  Message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
  Modal: { confirm: vi.fn() },
}))

import MobileKnowledgeDetail from '../MobileKnowledgeDetail.vue'

const stubs = {
  'icon-file': { template: '<i />' },
  'icon-right': { template: '<i />' },
  MobileArtifactPreview: { template: '<div />' },
}

describe('MobileKnowledgeDetail', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.getKnowledgeBase.mockResolvedValue({
      data: { id: 'kb-1', name: '素材库', description: '描述', document_count: 1, character_count: 20 },
    })
    mocks.getPartitions.mockResolvedValue({ data: [{ id: 'p1', name: '分区A' }] })
    mocks.getKnowledgeDocumentsWithPage.mockResolvedValue({
      data: {
        list: [
          {
            id: 'd1',
            name: 'demo.txt',
            media_type: 'document',
            status: 'completed',
            character_count: 20,
          },
        ],
        paginator: { current_page: 1, total_page: 1 },
      },
    })
    mocks.getKnowledgeSegmentsWithPage.mockResolvedValue({
      data: { list: [{ id: 's1', position: 1, content: '片段内容', speaker_index: 1 }] },
    })
    mocks.uploadKnowledgeDocument.mockResolvedValue({ code: 'success', data: {} })
    mocks.getKnowledgeBasesWithPage.mockResolvedValue({
      data: { list: [{ id: 'kb-1', name: '素材库' }], paginator: { current_page: 1, total_page: 1 } },
    })
  })

  it('加载知识库详情与素材列表，点击素材查看分片', async () => {
    const wrapper = mount(MobileKnowledgeDetail, { global: { stubs } })
    await flushPromises()
    expect(mocks.getKnowledgeBase).toHaveBeenCalledWith('kb-1')
    expect(mocks.getKnowledgeDocumentsWithPage).toHaveBeenCalledWith(
      'kb-1',
      expect.objectContaining({ current_page: 1, page_size: 20 }),
    )
    expect(wrapper.text()).toContain('素材库')
    expect(wrapper.text()).toContain('demo.txt')

    const docRow = wrapper.findAll('button').find((b) => b.text().includes('demo.txt'))
    expect(docRow).toBeTruthy()
    await docRow!.trigger('click')
    await flushPromises()
    expect(mocks.getKnowledgeSegmentsWithPage).toHaveBeenCalledWith(
      'kb-1',
      'd1',
      expect.objectContaining({ current_page: 1, page_size: 50 }),
    )
  })

  it('选择文件后上传素材并刷新列表', async () => {
    const wrapper = mount(MobileKnowledgeDetail, { global: { stubs } })
    await flushPromises()
    const input = wrapper.find('input[type="file"]')
    const file = new File(['hello'], 'hello.txt', { type: 'text/plain' })
    Object.defineProperty(input.element, 'files', { value: [file], configurable: true })
    await input.trigger('change')
    await flushPromises()
    expect(mocks.uploadKnowledgeDocument).toHaveBeenCalledWith('kb-1', expect.any(File))
  })

  it('点击切换库拉取全部知识库', async () => {
    const wrapper = mount(MobileKnowledgeDetail, { global: { stubs } })
    await flushPromises()
    await wrapper.find('[data-test="switch-kb"]').trigger('click')
    await flushPromises()
    expect(mocks.getKnowledgeBasesWithPage).toHaveBeenCalledWith(1, 50, '')
  })
})
