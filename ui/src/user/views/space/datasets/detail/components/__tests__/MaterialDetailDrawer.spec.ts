import { describe, expect, it, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

const mocks = vi.hoisted(() => ({
  getKnowledgeDocument: vi.fn(),
  getKnowledgeSegmentsWithPage: vi.fn(),
  triggerDocumentL2: vi.fn(),
  deleteKnowledgeDocument: vi.fn(),
  getPartitions: vi.fn(),
  listDocumentTags: vi.fn(),
  listKnowledgeTags: vi.fn(),
  updateKnowledgeDocument: vi.fn(),
  attachDocumentTag: vi.fn(),
  detachDocumentTag: vi.fn(),
  createKnowledgeTag: vi.fn(),
  reparseKnowledgeDocument: vi.fn(),
  suggestKnowledgeDocumentTags: vi.fn(),
  listKnowledgeImageGroups: vi.fn(),
  createKnowledgeImageGroup: vi.fn(),
  addKnowledgeImageGroupItem: vi.fn(),
  removeKnowledgeImageGroupItem: vi.fn(),
  listDocumentImageGroups: vi.fn(),
  messageSuccess: vi.fn(),
  messageError: vi.fn(),
  messageWarning: vi.fn(),
}))
vi.mock('@/shared/services/knowledge-base', () => ({
  getKnowledgeDocument: mocks.getKnowledgeDocument,
  getKnowledgeSegmentsWithPage: mocks.getKnowledgeSegmentsWithPage,
  triggerDocumentL2: mocks.triggerDocumentL2,
  deleteKnowledgeDocument: mocks.deleteKnowledgeDocument,
  getPartitions: mocks.getPartitions,
  listDocumentTags: mocks.listDocumentTags,
  listKnowledgeTags: mocks.listKnowledgeTags,
  updateKnowledgeDocument: mocks.updateKnowledgeDocument,
  attachDocumentTag: mocks.attachDocumentTag,
  detachDocumentTag: mocks.detachDocumentTag,
  createKnowledgeTag: mocks.createKnowledgeTag,
  reparseKnowledgeDocument: mocks.reparseKnowledgeDocument,
  suggestKnowledgeDocumentTags: mocks.suggestKnowledgeDocumentTags,
  listKnowledgeImageGroups: mocks.listKnowledgeImageGroups,
  createKnowledgeImageGroup: mocks.createKnowledgeImageGroup,
  addKnowledgeImageGroupItem: mocks.addKnowledgeImageGroupItem,
  removeKnowledgeImageGroupItem: mocks.removeKnowledgeImageGroupItem,
  listDocumentImageGroups: mocks.listDocumentImageGroups,
}))
vi.mock('@arco-design/web-vue', () => ({
  Message: {
    success: mocks.messageSuccess,
    error: mocks.messageError,
    warning: mocks.messageWarning,
  },
  Modal: {},
  Form: {},
}))

const material = {
  status: '状态',
  segmentCount: '分段数',
  characterCount: '字符数',
  triggerL2: 'L2 深度解析',
  noSegments: '暂无分段',
  delete: '删除素材',
  reassemble: '重新编排',
  reassembleTitle: '时间线编排',
  reassembleHint: '拖拽调整顺序，可删除段落或用其他素材的段落替换',
  reassembleDelete: '删除',
  reassembleReplace: '替换',
  reassembleReplaceTitle: '选择替换素材',
  reassemblePickDoc: '选择素材',
  reassemblePickSegment: '选择段落',
  reassembleSubmit: '生成成片',
  reassembleCancel: '取消',
  reassembleBack: '返回',
  reassembleSubmitted: '已提交后台处理，完成后会自动存入成品库',
  reassembleFailed: '编排提交失败，请稍后重试',
  reassembleEmpty: '暂无时间线段落，无法编排',
  reassembleNamePlaceholder: '成品名称（可选）',
  rename: '重命名',
  renamePlaceholder: '素材名称',
  movePartition: '所属分区',
  save: '保存',
  updateSuccess: '素材已更新',
  updateFailed: '更新素材失败',
  tags: '标签',
  addTag: '添加标签',
  newTagPlaceholder: '新标签名称',
  createTag: '创建',
  noTags: '暂无标签',
  tagAdded: '标签已添加',
  tagRemoved: '标签已移除',
  tagFailed: '标签操作失败',
  autoTag: '自动打标',
  suggestedTags: '推荐标签',
  addAll: '全部添加',
  autoTagEmpty: '没有找到合适的已有标签',
  autoTagFailed: '自动打标失败，请稍后重试',
  speaker: '说话人 {n}',
  imageGroups: '图片组',
  addToGroup: '加入图片组',
  newGroupPlaceholder: '新图片组名称',
  createGroup: '新建图片组',
  noGroups: '未加入图片组',
  groupAdded: '已加入图片组',
  groupRemoved: '已移出图片组',
  groupFailed: '图片组操作失败',
}
const documents = {
  reparse: '重新解析',
  reparseSubmitted: '已提交重新解析',
  reparseFailed: '重新解析失败',
  noPartition: '不分区',
  statuses: { completed: '已完成', processing: '解析中' },
}
const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  messages: {
    'zh-CN': { space: { datasets: { detail: { material }, documents } } },
    'en-US': {
      space: { datasets: { detail: { material: { ...material } }, documents } },
    },
  },
})

const stubs = {
  'a-drawer': { template: '<div><slot name="title" /><slot /></div>' },
  'a-button': {
    emits: ['click'],
    template: '<button type="button" @click="$emit(\'click\')"><slot /></button>',
  },
  'a-tag': {
    emits: ['close'],
    template:
      '<span><slot /><button v-if="$attrs.closable !== undefined" type="button" data-test="tag-close" @click="$emit(\'close\')">x</button></span>',
  },
  'a-input': {
    props: ['modelValue', 'placeholder'],
    emits: ['update:modelValue'],
    template:
      '<input :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" />',
  },
  'a-select': {
    props: ['modelValue', 'placeholder'],
    emits: ['update:modelValue'],
    template: '<div class="select-stub"><slot /></div>',
  },
  'a-option': {
    props: ['value'],
    template: '<span class="option-stub"><slot /></span>',
  },
  'a-empty': { template: '<div><slot name="description" /></div>' },
  'a-skeleton': { template: '<div />' },
  'timeline-editor-modal': {
    template: '<div v-if="visible" data-test="reassemble-modal" />',
    props: ['visible'],
  },
}

import MaterialDetailDrawer from '@/user/views/space/datasets/detail/components/MaterialDetailDrawer.vue'

const props = { knowledgeBaseId: 'kb-1', documentId: 'd1', visible: true }

describe('MaterialDetailDrawer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.getKnowledgeDocument.mockResolvedValue({
      data: { id: 'd1', name: 'demo.mp4', segment_count: 3, character_count: 500, status: 'completed' },
    })
    mocks.getKnowledgeSegmentsWithPage.mockResolvedValue({
      data: {
        list: [{ id: 's1', position: 1, content: 'some segment content' }],
        paginator: { current_page: 1, page_size: 20, total_page: 1, total_record: 1 },
      },
    })
    mocks.triggerDocumentL2.mockResolvedValue({ code: 'success', message: 'ok', data: {} })
    mocks.deleteKnowledgeDocument.mockResolvedValue({ code: 'success', message: 'ok', data: {} })
    mocks.getPartitions.mockResolvedValue({ data: [{ id: 'p1', name: '2026-12' }] })
    mocks.listDocumentTags.mockResolvedValue({ data: [] })
    mocks.listKnowledgeTags.mockResolvedValue({ data: [{ id: 'tag-1', name: '产品A' }] })
    mocks.updateKnowledgeDocument.mockResolvedValue({
      code: 'success',
      data: { id: 'd1', name: '新名称', partition_id: null },
    })
    mocks.attachDocumentTag.mockResolvedValue({ code: 'success', data: { id: 'link-1' } })
    mocks.detachDocumentTag.mockResolvedValue({ code: 'success', data: {} })
    mocks.createKnowledgeTag.mockResolvedValue({
      code: 'success',
      data: { id: 'tag-new', name: '新标签' },
    })
    mocks.reparseKnowledgeDocument.mockResolvedValue({ code: 'success', data: {} })
    mocks.suggestKnowledgeDocumentTags.mockResolvedValue({
      code: 'success',
      data: { suggestions: [{ id: 'tag-1', name: '产品A' }], applied: [] },
    })
    mocks.listKnowledgeImageGroups.mockResolvedValue({ data: [] })
    mocks.listDocumentImageGroups.mockResolvedValue({ data: [] })
    mocks.createKnowledgeImageGroup.mockResolvedValue({
      code: 'success',
      data: { id: 'g1', name: '产品图集' },
    })
    mocks.addKnowledgeImageGroupItem.mockResolvedValue({ code: 'success', data: { id: 'i1' } })
    mocks.removeKnowledgeImageGroupItem.mockResolvedValue({ code: 'success', data: {} })
  })

  it('打开时拉取文档详情与分段，渲染基本信息和分段内容', async () => {
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    expect(mocks.getKnowledgeDocument).toHaveBeenCalledWith('kb-1', 'd1')
    expect(mocks.getKnowledgeSegmentsWithPage).toHaveBeenCalled()
    expect(wrapper.text()).toContain('demo.mp4')
    expect(wrapper.text()).toContain('some segment content')
  })

  it('分段内容按 Markdown 渲染并保留换行与列表', async () => {
    mocks.getKnowledgeSegmentsWithPage.mockResolvedValue({
      data: {
        list: [
          {
            id: 's2',
            position: 1,
            content: '第一行\n第二行\n\n- 条目一\n- 条目二',
          },
        ],
        paginator: { current_page: 1, page_size: 20, total_page: 1, total_record: 1 },
      },
    })
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()

    const markdown = wrapper.find('.markdown-content')
    expect(markdown.exists()).toBe(true)
    expect(markdown.findAll('li')).toHaveLength(2)
    // breaks: true —— 单个换行渲染为 <br>，不再换行塌陷
    expect(markdown.html()).toContain('<br>')
  })

  it('点击 L2 深度解析调用 triggerDocumentL2 并复位 loading', async () => {
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    const l2Button = wrapper.findAll('button').find((b) => b.text().includes('L2 深度解析'))
    expect(l2Button).toBeTruthy()
    await l2Button!.trigger('click')
    expect(mocks.triggerDocumentL2).toHaveBeenCalledWith('kb-1', 'd1')
    await flushPromises()
    expect(mocks.messageSuccess).toHaveBeenCalled()
  })

  it('点击删除调用 deleteKnowledgeDocument 并 emit deleted', async () => {
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    const deleteButton = wrapper.findAll('button').find((b) => b.text().includes('删除素材'))
    expect(deleteButton).toBeTruthy()
    await deleteButton!.trigger('click')
    expect(mocks.deleteKnowledgeDocument).toHaveBeenCalledWith('kb-1', 'd1')
    expect(wrapper.emitted('deleted')).toBeTruthy()
  })

  it('视频成品带 playback_url 时渲染内联播放器', async () => {
    mocks.getKnowledgeDocument.mockResolvedValue({
      data: {
        id: 'd1',
        name: 'demo.mp4',
        media_type: 'video',
        playback_url: 'https://cos/out.mp4',
        segment_count: 0,
        character_count: 0,
        status: 'completed',
      },
    })
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    expect(wrapper.find('video').attributes('src')).toBe('https://cos/out.mp4')
  })

  it('分段带 frame_url 时渲染帧缩略图与时间标签', async () => {
    mocks.getKnowledgeSegmentsWithPage.mockResolvedValue({
      data: {
        list: [
          {
            id: 's1',
            position: 1,
            content: 'some segment content',
            frame_url: 'https://cos/f.jpg',
            start_sec: 3.2,
            end_sec: 8.7,
          },
        ],
        paginator: { current_page: 1, page_size: 20, total_page: 1, total_record: 1 },
      },
    })
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    expect(wrapper.find('img').attributes('src')).toBe('https://cos/f.jpg')
    expect(wrapper.text()).toContain('00:03')
  })

  it('视频素材显示重新编排按钮，点击后打开编排弹窗', async () => {
    mocks.getKnowledgeDocument.mockResolvedValue({
      data: {
        id: 'd1',
        name: 'demo.mp4',
        media_type: 'video',
        segment_count: 3,
        character_count: 0,
        status: 'completed',
      },
    })
    mocks.getKnowledgeSegmentsWithPage.mockResolvedValue({
      data: {
        list: [
          { id: 's1', position: 1, content: '段1', source: 'vision_timeline', start_sec: 0, end_sec: 5 },
        ],
        paginator: { current_page: 1, page_size: 20, total_page: 1, total_record: 1 },
      },
    })
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    const button = wrapper.find('[data-test="open-reassemble"]')
    expect(button.exists()).toBe(true)
    await button.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="reassemble-modal"]').exists()).toBe(true)
  })

  it('重命名并保存时调用 updateKnowledgeDocument 并 emit updated', async () => {
    mocks.getKnowledgeDocument.mockResolvedValue({
      data: {
        id: 'd1',
        name: 'demo.mp4',
        partition_id: 'p1',
        segment_count: 1,
        character_count: 10,
        status: 'completed',
      },
    })
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    const nameInput = wrapper.find('input[placeholder="素材名称"]')
    expect(nameInput.exists()).toBe(true)
    await nameInput.setValue('新名称')
    const saveButton = wrapper.findAll('button').find((b) => b.text().includes('保存'))
    expect(saveButton).toBeTruthy()
    await saveButton!.trigger('click')
    await flushPromises()

    expect(mocks.updateKnowledgeDocument).toHaveBeenCalledWith('kb-1', 'd1', {
      name: '新名称',
      partition_id: 'p1',
    })
    expect(mocks.messageSuccess).toHaveBeenCalled()
    expect(wrapper.emitted('updated')).toBeTruthy()
  })

  it('创建新标签后自动打标并刷新素材标签', async () => {
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    const tagInput = wrapper.find('input[placeholder="新标签名称"]')
    await tagInput.setValue('新标签')
    const createButton = wrapper.findAll('button').find((b) => b.text().includes('创建'))
    expect(createButton).toBeTruthy()
    await createButton!.trigger('click')
    await flushPromises()

    expect(mocks.createKnowledgeTag).toHaveBeenCalledWith('新标签')
    expect(mocks.attachDocumentTag).toHaveBeenCalledWith('kb-1', 'd1', 'tag-new')
    expect(wrapper.emitted('updated')).toBeFalsy()
  })

  it('已有标签可移除，调用 detachDocumentTag', async () => {
    mocks.listDocumentTags.mockResolvedValue({ data: [{ id: 'tag-1', name: '产品A' }] })
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('产品A')
    const closeButton = wrapper.find('[data-test="tag-close"]')
    expect(closeButton.exists()).toBe(true)
    await closeButton.trigger('click')
    await flushPromises()
    expect(mocks.detachDocumentTag).toHaveBeenCalledWith('kb-1', 'd1', 'tag-1')
  })

  it('已完成素材不显示重新解析按钮', async () => {
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    const reparseButton = wrapper.findAll('button').find((b) => b.text().includes('重新解析'))
    expect(reparseButton).toBeFalsy()
  })

  it('解析失败素材点击重新解析调用服务并 emit updated', async () => {
    mocks.getKnowledgeDocument.mockResolvedValue({
      data: {
        id: 'd1',
        name: 'demo.mp4',
        segment_count: 0,
        character_count: 0,
        status: 'error',
        error: '磁盘解析失败',
      },
    })
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    const reparseButton = wrapper.findAll('button').find((b) => b.text().includes('重新解析'))
    expect(reparseButton).toBeTruthy()
    await reparseButton!.trigger('click')
    await flushPromises()
    expect(mocks.reparseKnowledgeDocument).toHaveBeenCalledWith('kb-1', 'd1')
    expect(wrapper.emitted('updated')).toBeTruthy()
  })

  it('自动打标按钮拉取推荐标签，支持全部添加', async () => {
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    const autoTag = wrapper.find('[data-test="suggest-tags"]')
    expect(autoTag.exists()).toBe(true)
    await autoTag.trigger('click')
    await flushPromises()
    expect(mocks.suggestKnowledgeDocumentTags).toHaveBeenCalledWith('kb-1', 'd1', false)
    expect(wrapper.find('[data-test="suggested-tag"]').exists()).toBe(true)

    await wrapper.find('[data-test="apply-suggested-tags"]').trigger('click')
    await flushPromises()
    expect(mocks.attachDocumentTag).toHaveBeenCalledWith('kb-1', 'd1', 'tag-1')
  })

  it('图片素材可新建图片组并归入该组', async () => {
    mocks.getKnowledgeDocument.mockResolvedValue({
      data: {
        id: 'd1',
        name: 'product.png',
        media_type: 'image',
        segment_count: 1,
        character_count: 20,
        status: 'completed',
      },
    })
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('图片组')
    const groupInput = wrapper.find('input[placeholder="新图片组名称"]')
    expect(groupInput.exists()).toBe(true)
    await groupInput.setValue('产品图集')
    const createGroupButton = wrapper
      .findAll('button')
      .find((b) => b.text().includes('新建图片组'))
    expect(createGroupButton).toBeTruthy()
    await createGroupButton!.trigger('click')
    await flushPromises()
    expect(mocks.createKnowledgeImageGroup).toHaveBeenCalledWith('kb-1', {
      name: '产品图集',
      document_ids: ['d1'],
    })
  })

  it('分段展示说话人标签与 OCR 命中框', async () => {
    mocks.getKnowledgeSegmentsWithPage.mockResolvedValue({
      data: {
        list: [
          {
            id: 's1',
            position: 1,
            content: '画面文字：限时五折',
            frame_url: 'https://cos/p.png',
            speaker_index: 2,
            ocr_blocks: [
              { text: '限时五折', box_norm: [0.1, 0.2, 0.5, 0.4] },
            ],
          },
        ],
        paginator: { current_page: 1, page_size: 20, total_page: 1, total_record: 1 },
      },
    })
    const wrapper = mount(MaterialDetailDrawer, {
      props,
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('说话人 2')
    expect(wrapper.find('.border-brand').exists()).toBe(true)
  })
})
