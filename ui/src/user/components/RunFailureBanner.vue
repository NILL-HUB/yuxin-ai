<script setup lang="ts">
/**
 * 任务失败/中断提示条。
 *
 * 失败不再只显示一段冷冰冰的「请稍后重试」：这里给出服务端返回的可读原因，
 * 并提供「继续执行」入口——以当前会话上下文继续未完成的任务（不重跑已完成的步骤）。
 * 是否展示由页面决定（只在真实失败/超时事件后出现，用户停止不出现）。
 */
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'

defineProps<{
  hint?: string
  busy?: boolean
}>()

const emit = defineEmits<{ resume: []; dismiss: [] }>()
const { t } = useI18n()
</script>

<template>
  <div class="run-failure" role="status">
    <div class="run-failure__text">
      <p class="run-failure__title">{{ t('home.execution.failureTitle') }}</p>
      <p v-if="hint" class="run-failure__hint">{{ hint }}</p>
    </div>
    <div class="run-failure__actions">
      <AppButton variant="text" size="small" data-test="dismiss-failure" @click="emit('dismiss')">
        {{ t('home.execution.dismissFailure') }}
      </AppButton>
      <AppButton
        variant="primary"
        size="small"
        data-test="resume-failure"
        :loading="busy"
        @click="emit('resume')"
      >
        {{ t('home.execution.resumeAction') }}
      </AppButton>
    </div>
  </div>
</template>

<style scoped>
.run-failure {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
  padding: 10px 12px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-surface-2);
}

.run-failure__text {
  min-width: 0;
}

.run-failure__title {
  margin: 0;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--aicss-text);
}

.run-failure__hint {
  margin: 2px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--aicss-muted);
  overflow-wrap: anywhere;
}

.run-failure__actions {
  display: flex;
  flex: none;
  gap: 6px;
}
</style>
