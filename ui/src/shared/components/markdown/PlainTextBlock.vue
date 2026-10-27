<script setup lang="ts">
/**
 * 纯文本块：用于用户输入、错误信息、日志等**不应按 Markdown 解析**的内容。
 * 统一 `white-space: pre-wrap`，避免换行塌陷；`mono` 用于日志/代码片段。
 */
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    content?: string
    /** 限制显示行数（超出省略）；不传则完整展示 */
    lineClamp?: number
    /** 等宽字体（日志 / 代码片段） */
    mono?: boolean
  }>(),
  {
    content: '',
    lineClamp: 0,
    mono: false,
  },
)

const clampStyle = computed(() => {
  const lines = Number(props.lineClamp)
  if (!Number.isFinite(lines) || lines <= 0) return undefined
  return {
    display: '-webkit-box',
    WebkitBoxOrient: 'vertical' as const,
    WebkitLineClamp: String(lines),
    overflow: 'hidden',
  }
})
</script>

<template>
  <div
    class="plain-text-block"
    :class="{ 'plain-text-block--mono': mono, 'plain-text-block--clamped': Boolean(clampStyle) }"
    :style="clampStyle"
  >{{ content }}</div>
</template>

<style scoped>
.plain-text-block {
  min-width: 0;
  max-width: 100%;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  font-family: inherit;
}

.plain-text-block--mono {
  font-family: var(--aicss-font-mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace);
}
</style>
