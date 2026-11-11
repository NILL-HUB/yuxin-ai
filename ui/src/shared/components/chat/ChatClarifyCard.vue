<script setup lang="ts">
/**
 * 模糊提问澄清卡片（三选一）：A/B 为模型给出的候选，第三个入口是用户自定义输入。
 *
 * 为什么需要（2026-11-11 实测）：用户问「这样搭配着行吗」时，rerank top1 只有
 * 0.001（正常召回 0.02–0.9）——召回里最相关那条也是错的。硬猜只会误导，反问
 * 更接近人的行为：给出两个最可能的候选让他点，或者让他自己说清楚。
 *
 * 组件放 shared/components/chat/：用户端、管理端调试、应用对话等**所有对话框**
 * 共用同一份，文案全部走 i18n。
 */
import { useI18n } from 'vue-i18n'
import type { ClarifyOption, MemoryClarifyPrompt } from '@/shared/models/memory-clarify'

const props = defineProps<{
  prompt: MemoryClarifyPrompt
}>()

const emit = defineEmits<{
  (e: 'select', option: ClarifyOption): void
  (e: 'custom'): void
}>()

const { t } = useI18n()
</script>

<template>
  <div class="clarify-card" data-testid="chat-clarify-card">
    <p class="clarify-title">{{ t('memory.clarify.title') }}</p>
    <p class="clarify-hint">{{ t('memory.clarify.hint') }}</p>
    <div class="clarify-options">
      <button
        v-for="option in props.prompt.options"
        :key="option.id"
        type="button"
        class="clarify-option"
        :data-testid="`clarify-option-${option.id}`"
        @click="emit('select', option)"
      >
        <span class="clarify-badge">{{ option.id }}</span>
        <span class="clarify-label">{{ option.label }}</span>
      </button>
    </div>
    <button
      type="button"
      class="clarify-custom"
      data-testid="clarify-custom"
      @click="emit('custom')"
    >
      {{ t('memory.clarify.custom') }}
    </button>
  </div>
</template>

<style scoped>
.clarify-card {
  width: 100%;
  max-width: 600px;
  border: 1px solid var(--aicss-border, var(--color-border-2));
  border-radius: var(--aicss-radius-lg, 12px);
  background: var(--aicss-surface, var(--color-bg-2));
  padding: 14px 16px;
}
.clarify-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--aicss-text, var(--color-text-1));
}
.clarify-hint {
  margin-top: 4px;
  font-size: 12px;
  color: var(--aicss-muted, var(--color-text-3));
}
.clarify-options {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.clarify-option {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  width: 100%;
  text-align: left;
  padding: 8px 10px;
  border: 1px solid var(--aicss-border, var(--color-border-2));
  border-radius: var(--aicss-radius-md, 8px);
  background: transparent;
  cursor: pointer;
  transition: border-color 0.15s ease;
}
.clarify-option:hover {
  border-color: var(--aicss-accent, var(--primary-6));
}
.clarify-badge {
  flex: none;
  width: 18px;
  height: 18px;
  border-radius: 9px;
  font-size: 11px;
  line-height: 18px;
  text-align: center;
  color: var(--aicss-accent, var(--primary-6));
  background: var(--aicss-accent-weak, var(--primary-1));
}
.clarify-label {
  font-size: 13px;
  line-height: 1.5;
  color: var(--aicss-text, var(--color-text-1));
  overflow-wrap: anywhere;
}
.clarify-custom {
  margin-top: 8px;
  padding: 0;
  border: none;
  background: none;
  cursor: pointer;
  font-size: 12px;
  color: var(--aicss-muted, var(--color-text-3));
}
.clarify-custom:hover {
  color: var(--aicss-accent, var(--primary-6));
  text-decoration: underline;
}
</style>
