import MarkdownIt from 'markdown-it'
import type Token from 'markdown-it/lib/token.mjs'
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

const renderFence = (tokens: Token[], idx: number): string => {
  const token = tokens[idx] as { info?: unknown; content?: unknown }
  const info = String(token.info || '').trim()
  const language = info.split(/\s+/g)[0] || ''
  const normalizedLanguage = language.toLowerCase()
  const rawCode = String(token.content || '')
  const code = normalizedLanguage === 'json' ? prettyPrintJson(rawCode) : rawCode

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
  configureRenderer(md)
  markdownInstanceCache.set(typographer, md)
  return md
}

export const useMarkdownRenderer = (options: MarkdownRendererOptions = {}) => {
  const md = getMarkdownInstance(options.typographer ?? false)

  const renderMarkdown = (content: string) => {
    return md.render(content)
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
    renderMarkdownWithPlaceholder,
    handleMarkdownCopyClick,
  }
}
