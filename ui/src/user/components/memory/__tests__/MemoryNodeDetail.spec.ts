import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import MemoryNodeDetail from '../MemoryNodeDetail.vue'
import { createTestI18n } from '@/shared/i18n'
import type { MemoryDetail } from '@/shared/models/memory-graph'

/** 仅验证 props 透传：详情正文/空态由 MarkdownContent 负责渲染，单测不依赖渲染底座 */
const MarkdownStub = {
  props: ['content', 'emptyText', 'variant'],
  template: '<div class="md-stub">{{ content || emptyText }}</div>',
}

const slotStub = { template: '<div><slot /></div>' }

const detail: MemoryDetail = {
  memory_id: 'm-1',
  content: '用户偏好深色主题',
  memory_type: 'episode',
  confidence: 0.87,
  created_at: '2026-10-01T10:00:00Z',
  last_accessed_at: '2026-10-02T10:00:00Z',
  weight: 0.5,
  related: [{ node_id: 'n-1', weight: 0.8, relation: 'related_to', name: '暗色模式' }],
}

const stubs = {
  'a-spin': slotStub,
  MarkdownContent: MarkdownStub,
  'icon-bookmark': { template: '<i />' },
  'icon-message': { template: '<i />' },
  'icon-clock-circle': { template: '<i />' },
  'icon-schedule': { template: '<i />' },
  'icon-safe': { template: '<i />' },
  'icon-minus-circle': { template: '<i />' },
  'icon-down': { template: '<i />' },
  'icon-edit': { template: '<i />' },
  'icon-delete': { template: '<i />' },
}

const mountDetail = (overrides: Partial<MemoryDetail> = {}, locale: 'zh-CN' | 'en-US' = 'zh-CN') =>
  mount(MemoryNodeDetail, {
    props: { detail: { ...detail, ...overrides } },
    global: {
      // 默认语言由 src/shared/test/setup.ts 的全局 i18n 提供；仅在需要切语言时再装一份
      plugins: locale === 'zh-CN' ? [] : [createTestI18n(locale)],
      stubs,
    },
  })

describe('MemoryNodeDetail', () => {
  it('renders panel labels from the zh-CN dictionary (no hardcoded copy)', () => {
    const wrapper = mountDetail()
    const text = wrapper.text()

    expect(text).toContain('情景记忆')
    expect(text).toContain('87% 置信')
    expect(text).toContain('WARM')
    expect(text).toContain('来源：对话沉淀')
    expect(text).toContain('更新于')
    expect(text).toContain('创建于')
    expect(text).toContain('权重：0.50')
    expect(text).toContain('手动降权')
    expect(text).toContain('应用降权')
    expect(text).toContain('编辑记忆')
    expect(text).toContain('删除（进入回收站）')
    expect(text).toContain('彻底删除')
    expect(text).toContain('关联记忆')
    expect(text).toContain('暗色模式')
    // 未翻译的键会以裸键形式出现在页面上
    expect(text).not.toContain('memory.graph.detail')
  })

  it('renders the same labels from the en-US dictionary', () => {
    const wrapper = mountDetail({}, 'en-US')
    const text = wrapper.text()

    expect(text).toContain('Episode')
    expect(text).toContain('87% confidence')
    expect(text).toContain('Source: saved from conversation')
    expect(text).toContain('Updated')
    expect(text).toContain('Created')
    expect(text).toContain('Weight:')
    expect(text).toContain('0.50')
    expect(text).toContain('Manual decay')
    expect(text).toContain('Apply decay')
    expect(text).toContain('Edit memory')
    expect(text).toContain('Delete (move to recycle bin)')
    expect(text).toContain('Delete permanently')
    expect(text).toContain('Related memories')
    expect(text).not.toContain('memory.graph.detail')
  })

  it('passes the translated empty text when the memory has no body', () => {
    const wrapper = mountDetail({ content: '', name: '', summary: '', memory_type: 'episode' })
    expect(wrapper.get('.md-stub').text()).toBe('（无正文）')
  })

  it('joins entity name and summary with the translated separator', () => {
    const wrapper = mountDetail({
      content: '',
      name: 'GPT',
      summary: '常用模型',
      memory_type: 'entity',
    })
    expect(wrapper.get('.md-stub').text()).toBe('GPT：常用模型')
  })

  it('emits the existing actions so layout/interaction stays unchanged', async () => {
    const wrapper = mountDetail()
    const actions = wrapper.findAll('.detail-action')
    expect(actions).toHaveLength(3)
    await actions[0].trigger('click')
    await actions[1].trigger('click')
    await actions[2].trigger('click')
    expect(wrapper.emitted('edit')).toHaveLength(1)
    expect(wrapper.emitted('soft-delete')).toHaveLength(1)
    expect(wrapper.emitted('hard-delete')).toHaveLength(1)
  })
})
