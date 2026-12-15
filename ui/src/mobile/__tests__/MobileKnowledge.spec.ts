import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  getKnowledgeBasesWithPage: vi.fn(),
  createKnowledgeBase: vi.fn(),
  push: vi.fn(),
}))
vi.mock('@/shared/services/knowledge-base', () => ({
  getKnowledgeBasesWithPage: mocks.getKnowledgeBasesWithPage,
  createKnowledgeBase: mocks.createKnowledgeBase,
}))
vi.mock('vue-router', () => ({
  useRouter: () => ({ push: mocks.push, replace: vi.fn(), back: vi.fn() }),
}))
vi.mock('@arco-design/web-vue', () => ({
  Message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))

import MobileKnowledge from '../MobileKnowledge.vue'
import { IosButton, IosField } from '../components/ios'

const stubs = {
  'icon-book': { template: '<i />' },
  'icon-right': { template: '<i />' },
}

describe('MobileKnowledge', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.getKnowledgeBasesWithPage.mockResolvedValue({
      data: {
        list: [
          { id: 'kb-1', name: '素材库', description: '我的资料', document_count: 2, character_count: 100 },
        ],
        paginator: { current_page: 1, total_page: 1, total_record: 1 },
      },
    })
    mocks.createKnowledgeBase.mockResolvedValue({ code: 'success', data: {} })
  })

  it('加载并渲染知识库列表，点击进入详情', async () => {
    const wrapper = mount(MobileKnowledge, { global: { stubs } })
    await flushPromises()
    expect(mocks.getKnowledgeBasesWithPage).toHaveBeenCalledWith(1, 20, '')
    expect(wrapper.text()).toContain('素材库')
    const row = wrapper.findAll('button').find((b) => b.text().includes('素材库'))
    expect(row).toBeTruthy()
    await row!.trigger('click')
    expect(mocks.push).toHaveBeenCalledWith({
      name: 'mobile-knowledge-detail',
      params: { dataset_id: 'kb-1' },
    })
  })

  it('新建知识库提交名称/描述/板块类型', async () => {
    const wrapper = mount(MobileKnowledge, { global: { stubs } })
    await flushPromises()
    await wrapper.find('[data-test="create-kb"]').trigger('click')
    await flushPromises()
    const fields = wrapper.findAllComponents(IosField)
    const nameField = fields.find((f) => f.props('label') === '名称')
    const descField = fields.find((f) => f.props('label') === '描述')
    expect(nameField).toBeTruthy()
    await nameField!.vm.$emit('update:modelValue', '新产品库')
    await descField!.vm.$emit('update:modelValue', '描述')
    await flushPromises()
    const submit = wrapper
      .findAllComponents(IosButton)
      .find((b) => b.attributes('data-test') === 'submit-create-kb')
    expect(submit).toBeTruthy()
    await submit!.trigger('click')
    await flushPromises()
    expect(mocks.createKnowledgeBase).toHaveBeenCalledWith(
      expect.objectContaining({
        name: '新产品库',
        description: '描述',
        base_type: 'mixed',
        storage_location: 'cloud',
      }),
    )
  })
})
