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

  it('does not auto-link bare Chinese filenames as domains; explicit URLs stay clickable', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const filename = renderMarkdown('删好了，「走查审批测试.md」已经移入回收站。')
    expect(filename).not.toContain('href=')
    expect(filename).not.toContain('xn--')

    const url = renderMarkdown('详见 https://example.com/a')
    expect(url).toContain('href="https://example.com/a"')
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

  it('allows ./ ../ and plain relative links without opening a new tab', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const cases = [
      ['[文档](./guide/readme.md)', 'href="./guide/readme.md"'],
      ['[上级](../assets/logo.png)', 'href="../assets/logo.png"'],
      ['[图片](images/cover.png)', 'href="images/cover.png"'],
    ] as const

    for (const [markdown, href] of cases) {
      const html = renderMarkdown(markdown)
      expect(html).toContain(href)
      expect(html).not.toContain('target="_blank"')
    }
  })

  it('allows mailto without opening a new tab', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('[联系](mailto:hi@example.com)')

    expect(html).toContain('href="mailto:hi@example.com"')
    expect(html).not.toContain('target="_blank"')
  })

  it('rejects dangerous and malformed link protocols', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const outcomes: Array<[string, string]> = [
      ['[点我](javascript:alert(1))', 'href="javascript'],
      ['[数据](data:text/html;base64,PHNjcmlwdD4=)', 'href="data:'],
      ['[脚本](vbscript:msgbox(1))', 'href="vbscript'],
      ['[本地](file:///etc/passwd)', 'href="file:'],
      ['[站外](//evil.example.com)', 'href="//evil.example.com"'],
      ['[反斜杠](sandbox:/mnt/data/file.svg)', 'href="sandbox:/mnt/data/file.svg"'],
      ['[坏的](http://)', 'href="http://"'],
    ]

    for (const [markdown, forbidden] of outcomes) {
      expect(renderMarkdown(markdown)).not.toContain(forbidden)
    }

    // 危险协议保留原文，让用户看到「这是一个被拒绝的链接」而不是无声消失
    expect(renderMarkdown('[点我](javascript:alert(1))')).toContain('javascript:alert(1)')
  })

  it('rejects protocol-relative and backslash-prefixed links', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    expect(renderMarkdown('[站外](//evil.example.com)')).not.toContain('href="//evil.example.com"')
    expect(renderMarkdown('[反斜杠](/\\evil.example.com)')).not.toContain(
      'href="/\\evil.example.com"',
    )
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

  it('renders task list checkboxes with the checked state preserved', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('- [ ] 待办事项\n- [x] 已完成事项')

    expect(html).toContain('class="contains-task-list"')
    expect(html).toContain('class="task-list-item-checkbox"')
    expect(html).toContain('type="checkbox"')
    expect(html).toContain('checked=""')
    expect(html).not.toContain('disabled')
    expect(html).toContain('待办事项')
    expect(html).toContain('已完成事项')
  })

  it('renders footnotes', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('正文[^1]\n\n[^1]: 脚注内容')

    expect(html).toContain('class="footnote-ref"')
    expect(html).toContain('class="footnotes"')
    expect(html).toContain('footnote-backref')
    expect(html).toContain('脚注内容')
  })

  it('renders definition lists', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('术语\n: 定义内容')

    expect(html).toContain('<dl>')
    expect(html).toContain('<dt>术语</dt>')
    expect(html).toContain('<dd>定义内容</dd>')
  })

  it('renders inline and block KaTeX without throwing on bad syntax', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const inline = renderMarkdown('公式 $x^2$ 结束')
    expect(inline).toContain('class="katex"')
    expect(inline).not.toContain('katex-display')

    const block = renderMarkdown('$$\nx^2 + y^2\n$$')
    expect(block).toContain('katex-display')
    expect(block).toContain('katex')

    const broken = renderMarkdown('$\\notACommand$')
    expect(broken).toBeTruthy()

    // 回归：@vscode/markdown-it-katex 的多版本 katex 曾把 \int 拆成 \i + nt（红色错误）
    const integral = renderMarkdown('$$\n\\int_0^1 x^2 dx\n$$')
    expect(integral).toContain('∫')
    expect(integral).not.toContain('cf222e')

    // 货币符号与转义美元不应被当作公式
    expect(renderMarkdown('$5 and $6')).not.toContain('class="katex"')
    expect(renderMarkdown('\\$x\\$')).not.toContain('class="katex"')
  })

  it('renders inline markdown without a paragraph wrapper', () => {
    const { renderMarkdownInline } = useMarkdownRenderer()

    const html = renderMarkdownInline('**加粗** 与 `code`')

    expect(html).toContain('<strong>加粗</strong>')
    expect(html).toContain('<code>code</code>')
    expect(html).not.toContain('<p>')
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

  it('keeps mermaid source as a language-mermaid code block for lazy rendering', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    const html = renderMarkdown('```mermaid\ngraph TD;\nA-->B;\n```')

    expect(html).toContain('class="md-code-lang">mermaid<')
    expect(html).toContain('class="language-mermaid"')
    expect(extractCopyPayload(html)).toBe('graph TD;\nA-->B;\n')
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

  it('allows relative images and keeps alt text for dangerous image urls', () => {
    const { renderMarkdown } = useMarkdownRenderer()

    for (const src of ['images/cover.png', './cover.png', '../assets/cover.png', '/api/files/1']) {
      const html = renderMarkdown(`![相对图](${src})`)
      expect(html).toContain('<img')
      expect(html).toContain(`src="${src}"`)
      expect(html).toContain('loading="lazy"')
    }

    const dataImage = renderMarkdown('![内联](data:image/png;base64,AAAA)')
    expect(dataImage).not.toContain('<img')
    expect(dataImage).toContain('内联')

    const protocolRelative = renderMarkdown('![站外](//evil.example.com/a.png)')
    expect(protocolRelative).not.toContain('<img')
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
