<script setup lang="ts">
/**
 * 运行中提交选择弹窗（所有对话入口共用）。
 *
 * 当前任务还在执行时，用户提交的新消息必须显式选择：
 * - 排队等待（默认推荐，不打断当前任务）；
 * - 立即发送（停止当前任务并马上发送，代价是当前任务被中止）。
 */
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'
import AppModal from '@/shared/components/AppModal.vue'

const props = defineProps<{
  visible: boolean
  /** 当前任务标题/首句，帮助用户判断将要打断什么 */
  runningHint?: string
}>()

const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
  (e: 'queue'): void
  (e: 'interrupt'): void
}>()

const { t } = useI18n()

const close = () => emit('update:visible', false)
const onToggle = (value: boolean) => {
  if (props.visible && !value) close()
}
</script>

<template>
  <AppModal
    :visible="visible"
    :title="t('chat.queue.choiceTitle')"
    hide-footer
    unmount-on-close
    :width="'min(440px, 92vw)'"
    @update:visible="onToggle"
  >
    <p class="choice-hint">
      {{ runningHint || t('chat.queue.choiceHint') }}
    </p>
    <div class="choice-options">
      <AppButton
        variant="secondary"
        class="choice-option choice-option--recommended"
        data-test="chat-choice-queue"
        @click="emit('queue')"
      >
        <span class="choice-option__body">
          <span class="choice-option__title">{{ t('chat.queue.optionQueueTitle') }}</span>
          <span class="choice-option__desc">{{ t('chat.queue.optionQueueDesc') }}</span>
        </span>
      </AppButton>
      <AppButton
        variant="outline"
        class="choice-option"
        data-test="chat-choice-interrupt"
        @click="emit('interrupt')"
      >
        <span class="choice-option__body">
          <span class="choice-option__title">{{ t('chat.queue.optionInterruptTitle') }}</span>
          <span class="choice-option__desc">{{ t('chat.queue.optionInterruptDesc') }}</span>
        </span>
      </AppButton>
    </div>
    <div class="choice-actions">
      <AppButton variant="text" @click="close">{{ t('common.cancel') }}</AppButton>
    </div>
  </AppModal>
</template>

<style scoped>
.choice-hint {
  margin: 0 0 12px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--aicss-muted);
}

.choice-options {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.choice-option {
  width: 100%;
  height: auto;
  padding: 10px 12px;
}

.choice-option :deep(.arco-btn-content) {
  width: 100%;
  text-align: left;
}

.choice-option--recommended {
  border-color: var(--aicss-accent);
}

.choice-option__body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.choice-option__title {
  font-size: 13px;
  font-weight: 600;
  color: var(--aicss-text);
}

.choice-option__desc {
  font-size: 12px;
  color: var(--aicss-muted);
  white-space: normal;
}

.choice-actions {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}
</style>
