import MarkdownIt from 'markdown-it'
import type Token from 'markdown-it/lib/token.mjs'
import type StateBlock from 'markdown-it/lib/rules_block/state_block.mjs'
import type StateInline from 'markdown-it/lib/rules_inline/state_inline.mjs'
import taskLists from 'markdown-it-task-lists'
import footnote from 'markdown-it-footnote'
import deflist from 'markdown-it-deflist'
import katex from 'katex'
// KaTeX 样式必须走 JS import：Vite 才会重写包内 url(fonts/...) 并把字体产出到 dist。
import 'katex/dist/katex.min.css'
import hljs from 'highlight.js/lib/common'
import { Message } from '@arco-design/web-vue'
import { i18n } from '@/shared/i18n'
import { copyTextToClipboard } from '@/shared/utils/clipboard'
import {
  isExternalHttpUrl,
  isSafeImageUrl,
  isSafeMarkdownLink,
} from '@/shared/utils/safe-url'

type MarkdownRendererOptions = {
  typographer?: boolean
}

type CopyHandlerOptions = {
  successMessage?: string
}

/**
 * CJS/ESM 互操作：浏览器构建里 `@vscode/markdown-it-katex` 等 CJS 包可能被包成
 * `{ __esModule: true, default: fn }`，而 Vitest 的 Node interop 会自动取 `.default`。
 * 直接 `md.use(namespace)` 会在真实浏览器抛 `TypeError: e.apply is not a function`，
 * 导致整个 MarkdownContent 空白。这里统一取函数，并保留最后一个兜底。
 */
const resolvePlugin = <T>(moduleValue: T): T => {
  const namespace = moduleValue as unknown as { default?: unknown } | null
  const candidate =
    namespace && typeof namespace === 'object' && 'default' in namespace
      ? namespace.default
      : moduleValue
  return (typeof candidate === 'function' ? candidate : moduleValue) as T
}

type RendererPlugin = (md: MarkdownIt, options?: Record<string, unknown>) => void

/** 单个插件失败只降级该项能力（如公式退化为原文），不得让整块 Markdown 渲染失败。 */
const applyPlugin = (
  md: MarkdownIt,
  pluginName: string,
  plugin: unknown,
  options?: Record<string, unknown>,
) => {
  try {
    if (typeof plugin !== 'function') {
      throw new TypeError(`${pluginName} 插件导出不是函数`)
    }
    if (options === undefined) {
      md.use(plugin as RendererPlugin)
    } else {
      md.use(plugin as RendererPlugin, options)
    }
    return true
  } catch (error) {
    console.warn(`[markdown] ${pluginName} 插件初始化失败，已跳过该能力`, error)
    return false
  }
}

const translate = (key: string, values?: Record<string, unknown>) =>
  (values ? i18n.global.t(key, values) : i18n.global.t(key)) as string

const escapeHtml = (content: string) =>
  content
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')

/**
 * 模块级单例：按 typographer 变体缓存 MarkdownIt。
 * 此前每个 `useMarkdownRenderer()` 调用（每条消息、每个组件）都 `new MarkdownIt()`，
 * 流式对话里会反复构建渲染器与插件规则；这里只构建一次，规则本身是无状态的。
 */
const markdownInstanceCache = new Map<boolean, MarkdownIt>()

const safeEncodeURIComponent = (value: string): string => {
  try {
    return encodeURIComponent(value)
  } catch {
    // 流式输出里可能短暂出现孤立代理项——编码失败不能让整条消息渲染中断
    return ''
  }
}

const safeDecodeURIComponent = (value: string): string => {
  if (!value) return ''
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}

const prettyPrintJson = (code: string): string => {
  try {
    const parsed = JSON.parse(code) as unknown
    return JSON.stringify(parsed, null, 2) ?? code
  } catch {
    return code
  }
}

const KATEX_OPTIONS = { throwOnError: false, strict: false, errorColor: '#cf222e' } as const

const renderMath = (latex: string, displayMode: boolean): string => {
  try {
    return katex.renderToString(latex, { ...KATEX_OPTIONS, displayMode })
  } catch {
    return `<code class="katex-fallback">${escapeHtml(latex)}</code>`
  }
}

/**
 * 行内公式 `$...$`：直接调用顶层 KaTeX，不经过第三方 markdown-it 插件。
 *
 * 历史事故：`@vscode/markdown-it-katex` 内部依赖 katex 0.16，与顶层 0.19 并存时，
 * 浏览器构建把 `\int` 解析成 `\i` + `nt`（红色错误），块级公式不可用；Node 单测
 * 因模块解析路径不同而全绿。公式能力因此收敛到本文件的单一入口。
 */
const mathInlineRule = (state: StateInline, silent: boolean): boolean => {
  const start = state.pos
  const src = state.src
  if (src.charCodeAt(start) !== 0x24) return false
  if (src.charCodeAt(start + 1) === 0x24) return false

  const first = src[start + 1]
  if (first === undefined || /\s/.test(first) || /\d/.test(first)) return false

  let pos = start + 1
  while ((pos = src.indexOf('$', pos)) !== -1) {
    if (src.charCodeAt(pos - 1) !== 0x5c) break
    pos += 1
  }
  if (pos === -1) return false

  const content = src.slice(start + 1, pos)
  if (!content.trim() || /\s$/.test(content)) return false
  const after = src[pos + 1]
  if (after !== undefined && /\d/.test(after)) return false

  if (silent) return true
  const token = state.push('math_inline', 'math', 0)
  token.content = content
  token.markup = '$'
  state.pos = pos + 1
  return true
}

/** 块级公式 `$$ ... $$`：同行闭合或多行块均支持。 */
const mathBlockRule = (
  state: StateBlock,
  startLine: number,
  endLine: number,
  silent: boolean,
): boolean => {
  if (state.sCount[startLine] - state.blkIndent >= 4) return false
  const start = state.bMarks[startLine] + state.tShift[startLine]
  const max = state.eMarks[startLine]
  const lineText = state.src.slice(start, max)
  const openMatch = /^\s*\$\$/.exec(lineText)
  if (!openMatch) return false
  if (silent) return true

  let nextLine = startLine
  let content = ''
  const rest = lineText.slice(openMatch[0].length)
  const inlineEnd = rest.indexOf('$$')
  if (inlineEnd !== -1) {
    content = rest.slice(0, inlineEnd)
  } else {
    const lines: string[] = []
    if (rest.trim()) lines.push(rest)
    let closed = false
    for (nextLine = startLine + 1; nextLine < endLine; nextLine += 1) {
      const lineStart = state.bMarks[nextLine] + state.tShift[nextLine]
      const lineEnd = state.eMarks[nextLine]
      const text = state.src.slice(lineStart, lineEnd)
      const closeIndex = text.indexOf('$$')
      if (closeIndex !== -1) {
        const before = text.slice(0, closeIndex)
        if (before.trim()) lines.push(before)
        closed = true
        break
      }
      lines.push(text)
    }
    if (!closed) return false
    content = lines.join('\n')
  }

  const token = state.push('math_block', 'math', 0)
  token.block = true
  token.content = content.trim()
  token.map = [startLine, nextLine + 1]
  state.line = nextLine + 1
  return true
}

const renderFence = (tokens: Token[], idx: number): string => {
  const token = tokens[idx] as { info?: unknown; content?: unknown }
  const info = String(token.info || '').trim()
  const language = info.split(/\s+/g)[0] || ''
  const normalizedLanguage = language.toLowerCase()
  const rawCode = String(token.content || '')
  const code = normalizedLanguage === 'json' ? prettyPrintJson(rawCode) : rawCode

  // Mermaid 源码不交给 highlight.js：MarkdownContent 会在挂载后扫描
  // `pre code.language-mermaid`，动态 import('mermaid') 并替换为 SVG。
  // 失败时保留这个代码块，因此这里仍输出可复制的原始源码。
  if (normalizedLanguage === 'mermaid') {
    return `<div class="md-code-block md-mermaid-block">
      <div class="md-code-header">
        <span class="md-code-lang">mermaid</span>
        <button type="button" class="md-code-copy-btn" data-copy-code="${safeEncodeURIComponent(code)}">${escapeHtml(translate('chat.markdown.copyCode'))}</button>
      </div>
      <pre class="hljs"><code class="language-mermaid">${escapeHtml(code)}</code></pre>
    </div>`
  }

  let highlightedCode = escapeHtml(code)
  if (normalizedLanguage && hljs.getLanguage(normalizedLanguage)) {
    try {
      highlightedCode = hljs.highlight(code, {
        language: normalizedLanguage,
        ignoreIllegals: true,
      }).value
    } catch {
      highlightedCode = escapeHtml(code)
    }
  }

  // 未知语言保留原始语言名（旧实现一律显示 text，用户看不出是什么代码）
  const languageLabel = language || 'text'
  const encodedCode = safeEncodeURIComponent(code)

  return `<div class="md-code-block">
    <div class="md-code-header">
      <span class="md-code-lang">${escapeHtml(languageLabel)}</span>
      <button type="button" class="md-code-copy-btn" data-copy-code="${encodedCode}">${escapeHtml(translate('chat.markdown.copyCode'))}</button>
    </div>
    <pre class="hljs"><code>${highlightedCode}</code></pre>
  </div>`
}

const configureRenderer = (md: MarkdownIt) => {
  md.validateLink = (url: string) => isSafeMarkdownLink(url)

  // GFM 任务列表：enabled=true 保持复选框可点（disabled 由插件按 enabled 决定），
  // label=true 让整段文本可点击切换。
  applyPlugin(md, 'markdown-it-task-lists', resolvePlugin(taskLists), {
    enabled: true,
    label: true,
  })
  applyPlugin(md, 'markdown-it-footnote', resolvePlugin(footnote))
  applyPlugin(md, 'markdown-it-deflist', resolvePlugin(deflist))

  // 公式：行内 `$...$` 与块级 `$$...$$`，直接调用顶层 KaTeX（单一版本、单一入口）。
  md.inline.ruler.after('escape', 'math_inline', mathInlineRule)
  md.block.ruler.before('fence', 'math_block', mathBlockRule, {
    alt: ['paragraph', 'reference', 'blockquote', 'list'],
  })
  md.renderer.rules.math_inline = (tokens, idx) => renderMath(tokens[idx].content, false)
  md.renderer.rules.math_block = (tokens, idx) =>
    `<p class="katex-block">${renderMath(tokens[idx].content, true)}</p>`


  md.renderer.rules.fence = (tokens, idx) => renderFence(tokens, idx)

  // 图片：懒加载 + 不发送 Referer；非法/相对地址不产生破图，降级为 alt 文本
  md.renderer.rules.image = (tokens, idx, options, _env, self) => {
    const token = tokens[idx]
    const src = token.attrGet('src') || ''
    if (!isSafeImageUrl(src)) {
      token.attrSet('alt', token.content || token.attrGet('alt') || '')
      return escapeHtml(token.content || token.attrGet('alt') || '')
    }
    token.attrSet('loading', 'lazy')
    token.attrSet('referrerpolicy', 'no-referrer')
    return self.renderToken(tokens, idx, options)
  }

  // 外链新窗口打开并断开 opener 引用；站内相对路径 / 锚点保持当前页
  const defaultLinkOpen = md.renderer.rules.link_open
  md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
    const href = tokens[idx].attrGet('href') || ''
    if (isExternalHttpUrl(href)) {
      tokens[idx].attrSet('target', '_blank')
      tokens[idx].attrSet('rel', 'noopener noreferrer')
    }
    if (defaultLinkOpen) {
      return defaultLinkOpen(tokens, idx, options, env, self)
    }
    return self.renderToken(tokens, idx, options)
  }
}

const getMarkdownInstance = (typographer: boolean): MarkdownIt => {
  const cached = markdownInstanceCache.get(typographer)
  if (cached) return cached

  const md = new MarkdownIt({
    html: false,
    linkify: true,
    breaks: true,
    typographer,
  })
  // 只把带协议的显式 URL 变成链接。默认的 fuzzy 规则会把「走查审批测试.md」
  // 这类中文文件名当成域名（渲染成 http://xn--….md），用户一点就跳出站外。
  md.linkify.set({ fuzzyLink: false, fuzzyEmail: false })
  configureRenderer(md)
  markdownInstanceCache.set(typographer, md)
  return md
}

export const useMarkdownRenderer = (options: MarkdownRendererOptions = {}) => {
  const md = getMarkdownInstance(options.typographer ?? false)

  const renderMarkdown = (content: string) => {
    return md.render(content)
  }

  /** 行内渲染（不包裹 <p>）：用于步骤文本、标签等不能产生块级布局的场景。 */
  const renderMarkdownInline = (content: string) => {
    return md.renderInline(content)
  }

  const renderMarkdownWithPlaceholder = (content: string, placeholder: string) => {
    if (!content) {
      return `<div class="text-gray-400 text-sm">${escapeHtml(placeholder)}</div>`
    }
    return md.render(content)
  }

  const handleMarkdownCopyClick = async (
    event: MouseEvent,
    copyOptions: CopyHandlerOptions = {},
  ) => {
    const target = event.target as HTMLElement | null
    if (!target) return false

    const copyButton = target.closest('.md-code-copy-btn') as HTMLElement | null
    if (!copyButton) return false

    event.preventDefault()
    const encodedCode = copyButton.getAttribute('data-copy-code') || ''
    const code = safeDecodeURIComponent(encodedCode)
    try {
      await copyTextToClipboard(code)
    } catch {
      // 剪贴板不可用（权限/非安全上下文）时静默失败，不中断流式渲染
      return false
    }

    const defaultCopyText = translate('chat.markdown.copyCode')
    const copiedText = translate('chat.messages.codeCopied')
    const previousText = copyButton.textContent || defaultCopyText
    copyButton.textContent = copiedText
    copyButton.setAttribute('disabled', 'true')

    const resetTimer = copyButton.getAttribute('data-reset-timer')
    if (resetTimer) {
      globalThis.clearTimeout(Number(resetTimer))
    }

    const timer = globalThis.setTimeout(() => {
      copyButton.textContent = previousText
      copyButton.removeAttribute('disabled')
    }, 1200)

    copyButton.setAttribute('data-reset-timer', String(timer))

    if (copyOptions.successMessage) {
      Message.success(copyOptions.successMessage)
    }

    return true
  }

  return {
    renderMarkdown,
    renderMarkdownInline,
    renderMarkdownWithPlaceholder,
    handleMarkdownCopyClick,
  }
}
