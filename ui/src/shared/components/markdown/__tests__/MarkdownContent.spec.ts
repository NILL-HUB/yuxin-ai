import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

const mermaidMock = vi.hoisted(() => ({
  initialize: vi.fn(),
  render: vi.fn(async (_id: string, _code: string) => ({
    svg: '<svg data-test="mermaid-svg"></svg>',
  })),
}))

// 组件通过 `await import('mermaid')` 懒加载；这里断言它确实被调用，且失败时降级。
vi.mock('mermaid', () => ({ default: mermaidMock }))

import MarkdownContent from '../MarkdownContent.vue'

const MERMAID_FENCE = '```mermaid\ngraph TD;\nA-->B;\n```'

describe('MarkdownContent', () => {
  beforeEach(() => {
    mermaidMock.initialize.mockClear()
    mermaidMock.render.mockReset()
    mermaidMock.render.mockResolvedValue({ svg: '<svg data-test="mermaid-svg"></svg>' })
  })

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

  it('renders the inline variant without paragraph wrappers', () => {
    const wrapper = mount(MarkdownContent, {
      props: { content: '**加粗** 与 `code`', variant: 'inline' },
    })

    expect(wrapper.element.tagName).toBe('SPAN')
    expect(wrapper.classes()).toContain('markdown-inline')
    expect(wrapper.find('strong').exists()).toBe(true)
    expect(wrapper.find('code').exists()).toBe(true)
    expect(wrapper.find('p').exists()).toBe(false)
    expect(wrapper.find('.markdown-content').exists()).toBe(false)
  })

  it('renders the placeholder when content is empty', () => {
    const wrapper = mount(MarkdownContent, {
      props: { content: '', emptyText: '暂无内容' },
    })

    expect(wrapper.text()).toContain('暂无内容')
  })

  it('lazily imports mermaid and replaces the code block with an SVG', async () => {
    const wrapper = mount(MarkdownContent, { props: { content: MERMAID_FENCE } })

    expect(wrapper.find('pre code.language-mermaid').exists()).toBe(true)

    await vi.waitFor(() => {
      expect(wrapper.find('.md-mermaid').exists()).toBe(true)
    })

    expect(mermaidMock.initialize).toHaveBeenCalledWith(
      expect.objectContaining({ startOnLoad: false, securityLevel: 'strict' }),
    )
    expect(mermaidMock.render).toHaveBeenCalledTimes(1)
    expect(mermaidMock.render.mock.calls[0]?.[1]).toContain('graph TD;')
    expect(wrapper.find('.md-mermaid svg').exists()).toBe(true)
    expect(wrapper.find('pre code.language-mermaid').exists()).toBe(false)

    wrapper.unmount()
  })

  it('keeps the code block and shows a readable error when mermaid fails', async () => {
    mermaidMock.render.mockRejectedValueOnce(new Error('parse error'))

    const wrapper = mount(MarkdownContent, { props: { content: MERMAID_FENCE } })

    await vi.waitFor(() => {
      expect(wrapper.find('.md-mermaid-error').exists()).toBe(true)
    })

    expect(wrapper.find('pre code.language-mermaid').exists()).toBe(true)
    expect(wrapper.find('.md-mermaid').exists()).toBe(false)
    expect(wrapper.find('.md-mermaid-error').text().length).toBeGreaterThan(0)

    wrapper.unmount()
  })
})
