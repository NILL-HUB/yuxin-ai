<script setup lang="ts">
/**
 * 统一 Markdown 渲染组件（用户端所有回显的唯一入口）。
 *
 * - 渲染能力与安全策略全部来自 `useMarkdownRenderer`（html:false / 链接白名单 /
 *   图片懒加载 / 代码块复制 / 任务列表 / 脚注 / 定义列表 / KaTeX），组件本身不重复实现规则；
 * - 点击事件统一委托给 `handleMarkdownCopyClick`，代码块复制按钮在任何使用处都可用；
 * - `variant="compact"` 只收紧标题字号与间距；`variant="inline"` 用 `renderInline`
 *   输出行内片段（无 `<p>` 块），供步骤文本等行内场景使用；
 * - Mermaid 代码块在渲染后**动态 import**（不进首屏 vendor），替换为 SVG；
 *   失败时保留原始代码块并给出可读提示。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useMarkdownRenderer } from '@/shared/hooks/use-markdown-renderer'
import { useIsDarkTheme } from '@/shared/theme'

const props = withDefaults(
  defineProps<{
    content?: string
    variant?: 'full' | 'compact' | 'inline'
    emptyText?: string
    /** 是否接管代码块复制按钮点击（默认开启） */
    copyCode?: boolean
  }>(),
  {
    content: '',
    variant: 'full',
    emptyText: '',
    copyCode: true,
  },
)

const { t } = useI18n()
const { renderMarkdownInline, renderMarkdownWithPlaceholder, handleMarkdownCopyClick } =
  useMarkdownRenderer()
const isDark = useIsDarkTheme()

const containerRef = ref<HTMLElement | null>(null)

/**
 * 渲染异常时必须降级为纯文本而不是整块空白：
 * 历史事故——KaTeX 插件在浏览器里拿到 CJS 命名空间而非函数，`md.use` 抛错，
 * 所有 MarkdownContent 变成空 div，既有消息也一起消失。
 */
const renderState = computed(() => {
  try {
    return {
      html:
        props.variant === 'inline'
          ? renderMarkdownInline(props.content)
          : renderMarkdownWithPlaceholder(props.content, props.emptyText),
      failed: false,
    }
  } catch (error) {
    console.error('[MarkdownContent] Markdown 渲染失败，已降级为纯文本', error)
    return { html: '', failed: true }
  }
})

const html = computed(() => renderState.value.html)
const renderFailed = computed(() => renderState.value.failed)

const handleClick = async (event: MouseEvent) => {
  if (!props.copyCode) return
  await handleMarkdownCopyClick(event)
}

/** 递增令牌：内容/主题变化后，旧的异步渲染结果必须丢弃，避免覆盖新 DOM。 */
let mermaidRenderToken = 0
let mermaidIdSeed = 0

const applyMermaidError = (anchor: HTMLElement) => {
  const wrapper = anchor.parentElement?.parentElement
  if (!wrapper || wrapper.querySelector('.md-mermaid-error')) return
  const errorNode = document.createElement('div')
  errorNode.className = 'md-mermaid-error'
  errorNode.setAttribute('role', 'alert')
  errorNode.textContent = t('chat.markdown.mermaidError')
  anchor.insertAdjacentElement('afterend', errorNode)
}

const renderMermaidBlocks = async () => {
  const root = containerRef.value
  if (!root || props.variant === 'inline') return

  const codeNodes = Array.from(
    root.querySelectorAll<HTMLElement>('pre code.language-mermaid'),
  ).filter((node) => !node.dataset.mermaidRendered)
  if (!codeNodes.length) return

  // 先占位标记，避免同一轮 watch 重入时重复渲染
  codeNodes.forEach((node) => {
    node.dataset.mermaidRendered = 'pending'
  })

  const token = ++mermaidRenderToken

  let mermaid: typeof import('mermaid').default
  try {
    mermaid = (await import('mermaid')).default
  } catch {
    codeNodes.forEach((node) => {
      node.dataset.mermaidRendered = 'error'
      applyMermaidError(node)
    })
    return
  }

  if (token !== mermaidRenderToken) return

  mermaid.initialize({
    startOnLoad: false,
    securityLevel: 'strict',
    theme: isDark.value ? 'dark' : 'default',
  })

  for (const node of codeNodes) {
    if (token !== mermaidRenderToken) return
    const pre = node.closest('pre')
    if (!pre || !root.contains(pre)) continue

    const source = node.textContent || ''
    if (!source.trim()) {
      node.dataset.mermaidRendered = 'error'
      continue
    }

    try {
      const id = `md-mermaid-${++mermaidIdSeed}-${token}`
      const { svg } = await mermaid.render(id, source)
      if (token !== mermaidRenderToken || !root.contains(pre)) return
      const container = document.createElement('div')
      container.className = 'md-mermaid'
      container.innerHTML = svg
      pre.replaceWith(container)
      node.dataset.mermaidRendered = 'done'
    } catch {
      node.dataset.mermaidRendered = 'error'
      applyMermaidError(node)
    }
  }
}

const scheduleMermaidRender = () => {
  if (props.variant === 'inline') return
  void nextTick(() => {
    void renderMermaidBlocks()
  })
}

watch(() => [props.content, props.variant, isDark.value], scheduleMermaidRender, {
  immediate: true,
})

onMounted(scheduleMermaidRender)

onBeforeUnmount(() => {
  mermaidRenderToken += 1
  containerRef.value = null
})
</script>

<template>
  <span v-if="variant === 'inline'" class="markdown-inline" @click="handleClick">
    <template v-if="renderFailed">{{ content }}</template>
    <template v-else><span v-html="html"></span></template>
  </span>
  <div v-else class="markdown-content" :class="`markdown-content--${variant}`">
    <pre v-if="renderFailed" class="markdown-content__fallback">{{ content }}</pre>
    <div v-else ref="containerRef" class="markdown-body" v-html="html" @click="handleClick"></div>
    <slot></slot>
  </div>
</template>

<style scoped>
.markdown-content {
  min-width: 0;
  max-width: 100%;
}

.markdown-content :deep(.markdown-body) {
  background: transparent;
}

.markdown-inline {
  min-width: 0;
  max-width: 100%;
  overflow-wrap: anywhere;
}

.markdown-content__fallback {
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--aicss-text, var(--color-fg-default));
  font-family: inherit;
  font-size: inherit;
  line-height: 1.5;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.markdown-content--compact :deep(h1) {
  padding-top: 0;
  margin: 12px 0 6px;
  font-size: 17px;
  line-height: 1.35;
  border-bottom: 0;
}

.markdown-content--compact :deep(h2) {
  padding-top: 0;
  margin: 10px 0 5px;
  font-size: 16px;
  line-height: 1.35;
  border-bottom: 0;
}

.markdown-content--compact :deep(h3) {
  padding-top: 0;
  margin: 8px 0 4px;
  font-size: 15px;
  line-height: 1.35;
}

.markdown-content--compact :deep(h4),
.markdown-content--compact :deep(h5),
.markdown-content--compact :deep(h6) {
  padding-top: 0;
  margin: 6px 0 3px;
  font-size: 13px;
  line-height: 1.4;
}
</style>
