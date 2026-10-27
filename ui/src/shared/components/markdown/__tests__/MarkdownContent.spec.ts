import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import MarkdownContent from '../MarkdownContent.vue'

describe('MarkdownContent', () => {
  it('renders tables, fenced code blocks and safe external links', () => {
    const wrapper = mount(MarkdownContent, {
      props: {
        content: [
          '| 名称 | 数量 |',
          '| --- | --- |',
          '| 苹果 | 3 |',
          '',
          '```json',
          '{"a":1}',
          '```',
          '',
          '[官网](https://example.com)',
        ].join('\n'),
      },
    })

    expect(wrapper.find('table').exists()).toBe(true)
    expect(wrapper.find('th').text()).toBe('名称')
    expect(wrapper.find('.md-code-block').exists()).toBe(true)
    expect(wrapper.find('.md-code-copy-btn').text()).toBe('复制代码')
    expect(wrapper.find('a').attributes('href')).toBe('https://example.com')
    expect(wrapper.find('a').attributes('target')).toBe('_blank')
    expect(wrapper.find('a').attributes('rel')).toBe('noopener noreferrer')
  })

  it('escapes raw HTML instead of rendering it', () => {
    const wrapper = mount(MarkdownContent, {
      props: { content: '<script>alert("xss")</script>' },
    })

    expect(wrapper.find('script').exists()).toBe(false)
    expect(wrapper.text()).toContain('<script>alert("xss")</script>')
  })

  it('applies the compact variant class without affecting the full variant', () => {
    const compact = mount(MarkdownContent, {
      props: { content: '# 标题', variant: 'compact' },
    })
    const full = mount(MarkdownContent, {
      props: { content: '# 标题', variant: 'full' },
    })

    expect(compact.classes()).toContain('markdown-content--compact')
    expect(full.classes()).toContain('markdown-content--full')
    expect(full.classes()).not.toContain('markdown-content--compact')
  })

  it('renders the placeholder when content is empty', () => {
    const wrapper = mount(MarkdownContent, {
      props: { content: '', emptyText: '暂无内容' },
    })

    expect(wrapper.text()).toContain('暂无内容')
  })
})
