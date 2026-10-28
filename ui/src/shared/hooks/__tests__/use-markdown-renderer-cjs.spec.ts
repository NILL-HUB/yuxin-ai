import { describe, expect, it, vi } from 'vitest'

/**
 * 回归：浏览器构建里 CJS 插件可能以 `{ __esModule: true, default: fn }` 命名空间形式
 * 被 import，而 Node/Vitest interop 会自动取 `.default`。这里强制模拟命名空间形态，
 * 断言渲染器仍能解包成函数并成功 `md.use`，避免线上 `e.apply is not a function`。
 */
const pluginMocks = vi.hoisted(() => ({
  taskLists: vi.fn((md: any) => {
    md.core.ruler.push('mock-task-lists', () => {})
  }),
  footnote: vi.fn((md: any) => {
    md.core.ruler.push('mock-footnote', () => {})
  }),
  deflist: vi.fn((md: any) => {
    md.core.ruler.push('mock-deflist', () => {})
  }),
}))

vi.mock('markdown-it-task-lists', () => ({ __esModule: true, default: pluginMocks.taskLists }))
vi.mock('markdown-it-footnote', () => ({ __esModule: true, default: pluginMocks.footnote }))
vi.mock('markdown-it-deflist', () => ({ __esModule: true, default: pluginMocks.deflist }))

describe('useMarkdownRenderer CJS 互操作', () => {
  it('unwraps { __esModule, default } plugin namespaces and keeps rendering', async () => {
    vi.resetModules()
    const { useMarkdownRenderer } = await import('@/shared/hooks/use-markdown-renderer')

    const html = useMarkdownRenderer().renderMarkdown('| 名称 | 数量 |\n| --- | --- |\n| 苹果 | 3 |')

    expect(pluginMocks.taskLists).toHaveBeenCalledTimes(1)
    expect(pluginMocks.footnote).toHaveBeenCalledTimes(1)
    expect(pluginMocks.deflist).toHaveBeenCalledTimes(1)
    expect(html).toContain('<table>')
    expect(html).toContain('苹果')
  })

  it('isolates a failing third-party plugin without breaking math or tables', async () => {
    pluginMocks.footnote.mockImplementationOnce(() => {
      throw new TypeError('e.apply is not a function')
    })
    vi.resetModules()
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})

    const { useMarkdownRenderer } = await import('@/shared/hooks/use-markdown-renderer')
    const html = useMarkdownRenderer().renderMarkdown('$E=mc^2$\n\n| a |\n| - |\n| b |')

    expect(html).toContain('<table>')
    // 公式使用内置 KaTeX 规则，不依赖第三方插件：插件失败不影响公式
    expect(html).toContain('class="katex"')
    expect(warn).toHaveBeenCalledWith(
      expect.stringContaining('markdown-it-footnote'),
      expect.any(TypeError),
    )
  })
})
