<script setup lang="ts">
/**
 * 思考行（ZCode 风格 reasoning 折叠块，2026-11-28）。
 *
 * 一轮 run 里模型的思考/前言单独成行：进行中显示「思考中」（渐变文字），
 * 结束后显示「思考了 N 秒」；默认折叠，点开看完整思考内容。
 * 数据来自 `agent_progress` 的 narration（kind=thought），不展示工具参数/JSON。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { ProgressEntry } from '@/shared/views/chat-progress'
import { formatRunDuration } from '@/shared/views/chat-progress'

const props = withDefaults(
  defineProps<{
    entries: ProgressEntry[]
    /** 本段思考耗时（秒）；0/未传时只显示「思考过程」 */
    durationSeconds?: number
    /** 仍在思考（流式） */
    streaming?: boolean
  }>(),
  { durationSeconds: 0, streaming: false },
)

const { t } = useI18n()
const expanded = ref(false)

const texts = computed(() => {
  const seen = new Set<string>()
  const lines: string[] = []
  props.entries.forEach((entry) => {
    const narration = (entry.payload.narration || {}) as Record<string, unknown>
    const text = String(narration.text || '').trim()
    if (!text || seen.has(text)) return
    seen.add(text)
    lines.push(text)
  })
  return lines
})

const title = computed(() => {
  if (props.streaming) return t('chat.reasoning.thinking')
  if (props.durationSeconds > 0) {
    return t('chat.reasoning.done', {
      duration: formatRunDuration(props.durationSeconds, t),
    })
  }
  return t('chat.reasoning.title')
})
</script>

<template>
  <div v-if="texts.length" class="chat-reasoning" data-test="chat-reasoning">
    <button
      type="button"
      class="chat-reasoning__trigger"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      <span
        class="chat-reasoning__title"
        :class="{ 'is-thinking': props.streaming }"
      >{{ title }}</span>
      <svg
        class="chat-reasoning__chevron"
        :class="{ 'is-open': expanded }"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <path d="M6 9l6 6 6-6" />
      </svg>
    </button>
    <div v-if="expanded" class="chat-reasoning__content">
      <p v-for="(text, index) in texts" :key="index" class="chat-reasoning__text">
        {{ text }}
      </p>
    </div>
  </div>
</template>

<style scoped>
.chat-reasoning {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
}
.chat-reasoning__trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  align-self: flex-start;
  padding: 2px 0;
  border: 0;
  background: transparent;
  color: var(--aicss-muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.chat-reasoning__title {
  font-weight: 500;
}
.chat-reasoning__title.is-thinking {
  background: linear-gradient(
    90deg,
    var(--aicss-muted),
    var(--aicss-accent),
    var(--aicss-muted)
  );
  background-size: 200% 100%;
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
  animation: chat-reasoning-shimmer 1.6s linear infinite;
}
.chat-reasoning__chevron {
  width: 12px;
  height: 12px;
  transition: transform 0.16s ease;
}
.chat-reasoning__chevron.is-open {
  transform: rotate(180deg);
}
.chat-reasoning__content {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 320px;
  overflow-y: auto;
  padding: 8px 10px;
  border-radius: 10px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface-2);
}
.chat-reasoning__text {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 12px;
  line-height: 1.6;
  color: var(--aicss-text-2);
}
@keyframes chat-reasoning-shimmer {
  from {
    background-position: 0% 0;
  }
  to {
    background-position: -200% 0;
  }
}
</style>
