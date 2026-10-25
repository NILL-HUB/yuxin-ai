<script setup lang="ts">
/**
 * 工作台首页（通用容器落点）。
 *
 * 工作台是**当前上下文**的通用容器，不是任何单一功能的展示区：
 * - 对话作用域：说明这里承载本会话的作业内容，并给出「本会话成片草稿」入口；
 * - 非对话作用域：说明从文件中心/图片等入口打开的内容会出现在这里。
 *
 * 禁止在此列出「账号下全部草稿」——草稿必须按会话隔离（见 VideoDraftListPanel）。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { pushWorkbench, workbenchState } from '@/shared/views/workbench'

const { t } = useI18n()

const hasConversation = computed(() => Boolean(workbenchState.conversationId))

const openDraftList = () => {
  pushWorkbench({ type: 'video_draft_list' })
}
</script>

<template>
  <div class="wb-home">
    <div class="wb-home__empty">
      <p class="wb-home__title">{{ t('workbench.home.title') }}</p>
      <p class="wb-home__hint">
        {{ hasConversation ? t('workbench.home.sessionHint') : t('workbench.home.globalHint') }}
      </p>
      <button v-if="hasConversation" type="button" class="wb-home__action" @click="openDraftList">
        {{ t('workbench.home.openDraftList') }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.wb-home {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  padding: 16px 14px;
}
.wb-home__empty {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  padding: 18px 14px;
  border: 1px dashed var(--aicss-border, #e5e7eb);
  border-radius: 8px;
}
.wb-home__title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--aicss-text, #111827);
}
.wb-home__hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--aicss-text-2, #6b7280);
}
.wb-home__action {
  margin-top: 4px;
  padding: 5px 10px;
  font-size: 12px;
  border-radius: 6px;
  border: 1px solid var(--aicss-accent, #2d6bff);
  background: var(--aicss-accent, #2d6bff);
  color: #fff;
  cursor: pointer;
}
.wb-home__action:hover {
  filter: brightness(1.06);
}
</style>
