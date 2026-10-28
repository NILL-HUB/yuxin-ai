import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

vi.mock('@/shared/hooks/use-markdown-renderer', () => ({
  useMarkdownRenderer: () => ({
    renderMarkdown: () => {
      throw new Error('katex plugin boom')
    },
    renderMarkdownInline: () => {
      throw new Error('katex plugin boom')
    },
    renderMarkdownWithPlaceholder: () => {
      throw new Error('katex plugin boom')
    },
    handleMarkdownCopyClick: async () => false,
  }),
}))

import MarkdownContent from '../MarkdownContent.vue'

describe('MarkdownContent 渲染降级', () => {
  it('falls back to visible plain text instead of a blank block', () => {
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const wrapper = mount(MarkdownContent, {
      props: { content: '**加粗** 与 `code`\n\n- 列表' },
    })

    const fallback = wrapper.find('pre.markdown-content__fallback')
    expect(fallback.exists()).toBe(true)
    expect(fallback.text()).toContain('**加粗** 与 `code`')
    expect(wrapper.find('.markdown-body').exists()).toBe(false)
    expect(wrapper.text().length).toBeGreaterThan(0)
    expect(errorSpy).toHaveBeenCalled()

    wrapper.unmount()
  })

  it('keeps the inline variant readable when rendering throws', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const wrapper = mount(MarkdownContent, {
      props: { content: '步骤 `npm test`', variant: 'inline' },
    })

    expect(wrapper.element.tagName).toBe('SPAN')
    expect(wrapper.classes()).toContain('markdown-inline')
    expect(wrapper.text()).toContain('步骤 `npm test`')

    wrapper.unmount()
  })
})
