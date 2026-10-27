<script setup lang="ts">
/**
 * 统一 Markdown 渲染组件（用户端所有回显的唯一入口）。
 *
 * - 渲染能力与安全策略全部来自 `useMarkdownRenderer`（html:false / 链接白名单 /
 *   图片懒加载 / 代码块复制），组件本身不重复实现规则；
 * - 点击事件统一委托给 `handleMarkdownCopyClick`，代码块复制按钮在任何使用处都可用；
 * - `variant="compact"` 只收紧标题字号与间距，不影响 full 变体。
 */
import { computed } from 'vue'
import { useMarkdownRenderer } from '@/shared/hooks/use-markdown-renderer'

const props = withDefaults(
  defineProps<{
    content?: string
    variant?: 'full' | 'compact'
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

const { renderMarkdownWithPlaceholder, handleMarkdownCopyClick } = useMarkdownRenderer()

const html = computed(() => renderMarkdownWithPlaceholder(props.content, props.emptyText))

const handleClick = async (event: MouseEvent) => {
  if (!props.copyCode) return
  await handleMarkdownCopyClick(event)
}
</script>

<template>
  <div class="markdown-content" :class="`markdown-content--${variant}`">
    <div class="markdown-body" v-html="html" @click="handleClick"></div>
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
