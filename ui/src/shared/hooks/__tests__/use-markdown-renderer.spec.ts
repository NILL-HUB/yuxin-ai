import { describe, expect, it } from 'vitest'
import { useMarkdownRenderer } from '@/shared/hooks/use-markdown-renderer'

const extractCopyPayload = (html: string): string => {
  const match = html.match(/data-copy-code="([^"]*)"/)
  if (!match) return ''
  return decodeURIComponent(match[1])
}

describe('useMarkdownRenderer', () => {
  it('renders http links as clickable anchors in a new tab with a safe rel', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('[下载附件](https://example.com/file.svg)')

    expect(html).toContain('href="https://example.com/file.svg"')
    expect(html).toContain('target="_blank"')
    expect(html).toContain('rel="noopener noreferrer"')
  })

  it('keeps site-relative links and anchors in the same tab (no target)', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const relative = renderMarkdown('[文档](/docs/guide)')
    expect(relative).toContain('href="/docs/guide"')
    expect(relative).not.toContain('target="_blank"')

    const anchor = renderMarkdown('[跳转](#section-1)')
    expect(anchor).toContain('href="#section-1"')
    expect(anchor).not.toContain('target="_blank"')
  })

  it('allows mailto without opening a new tab', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('[联系](mailto:hi@example.com)')

    expect(html).toContain('href="mailto:hi@example.com"')
    expect(html).not.toContain('target="_blank"')
  })

  it('rejects dangerous and malformed link protocols', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const script = renderMarkdown('[点我](javascript:alert(1))')
    expect(script).not.toContain('href="javascript')
    expect(script).toContain('javascript:alert(1)')

    const data = renderMarkdown('[数据](data:text/html;base64,PHNjcmlwdD4=)')
    expect(data).not.toContain('href="data:')

    const protocolRelative = renderMarkdown('[站外](//evil.example.com)')
    expect(protocolRelative).not.toContain('href="//evil.example.com"')

    const malformed = renderMarkdown('[坏的](http://)')
    expect(malformed).not.toContain('href="http://"')
  })

  it('rejects sandbox links from markdown output', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('[下载附件](sandbox:/mnt/data/file.svg)')

    expect(html).not.toContain('href="sandbox:/mnt/data/file.svg"')
    expect(html).toContain('[下载附件](sandbox:/mnt/data/file.svg)')
  })

  it('renders GFM tables', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('| 名称 | 数量 |\n| --- | --- |\n| 苹果 | 3 |')

    expect(html).toContain('<table>')
    expect(html).toContain('<th>名称</th>')
    expect(html).toContain('<td>苹果</td>')
  })

  it('renders strikethrough', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('~~旧结论~~ 新结论')

    expect(html).toContain('<s>旧结论</s>')
  })

  it('wraps fenced code with header, language label and copy payload', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('```typescript\nconst answer = 42\n```')

    expect(html).toContain('class="md-code-block"')
    expect(html).toContain('class="md-code-lang">typescript<')
    expect(html).toContain('class="md-code-copy-btn"')
    expect(html).toContain('hljs-keyword')
    expect(extractCopyPayload(html)).toBe('const answer = 42\n')
  })

  it('pretty-prints JSON fences and keeps the original code for copy', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('```json\n{"a":1,"nested":{"b":[1,2]}}\n```')

    expect(html).toContain('class="md-code-lang">json<')
    expect(extractCopyPayload(html)).toBe(
      '{\n  "a": 1,\n  "nested": {\n    "b": [\n      1,\n      2\n    ]\n  }\n}',
    )
  })

  it('keeps invalid JSON fences as-is', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('```json\n{"a":}\n```')

    expect(extractCopyPayload(html)).toBe('{"a":}\n')
  })

  it('keeps the original language name for unknown fences instead of showing text', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('```foobar\nconst a = 1 < 2\n```')

    expect(html).toContain('class="md-code-lang">foobar<')
    expect(html).toContain('&lt;')
  })

  it('adds lazy loading and no-referrer to images', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('![封面](https://example.com/cover.png)')

    expect(html).toContain('<img')
    expect(html).toContain('loading="lazy"')
    expect(html).toContain('referrerpolicy="no-referrer"')
  })

  it('does not produce broken images for relative or dangerous image urls (alt is kept)', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const relative = renderMarkdown('![相对图](images/cover.png)')
    expect(relative).not.toContain('<img')
    expect(relative).toContain('相对图')

    const dataImage = renderMarkdown('![内联](data:image/png;base64,AAAA)')
    expect(dataImage).not.toContain('<img')
    expect(dataImage).toContain('内联')
  })

  it('escapes raw HTML instead of executing it', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('<img src=x onerror="alert(1)"><script>alert(2)</script>')

    expect(html).not.toContain('<img src=x')
    expect(html).not.toContain('<script>')
    expect(html).toContain('&lt;img src=x')
    expect(html).toContain('&lt;script&gt;alert(2)&lt;/script&gt;')
  })
})
