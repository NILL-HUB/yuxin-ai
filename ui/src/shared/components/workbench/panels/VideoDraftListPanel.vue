<script setup lang="ts">
/**
 * 工作台「本会话草稿」列表。
 *
 * 草稿属于具体对话：只列当前工作台作用域（conversation_id）创建的草稿。
 * 没有会话上下文时**不展示任何草稿**——工作台服务当前上下文，不是「账号下全部草稿」。
 */
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getErrorMessage } from '@/shared/utils/error'
import { listVideoDrafts, type VideoDraftPayload } from '@/shared/services/video-drafts'
import { pushWorkbench, workbenchState } from '@/shared/views/workbench'

const emit = defineEmits<{ (e: 'compose', text: string): void }>()
const { t } = useI18n()

const drafts = ref<VideoDraftPayload[]>([])
const loading = ref(false)
const errorText = ref('')

const conversationId = computed(() => String(workbenchState.conversationId || '').trim())

const STATUS_I18N: Record<string, string> = {
  draft: 'workbench.videoDraft.statusDraft',
  rendering: 'workbench.videoDraft.statusRendering',
  rendered: 'workbench.videoDraft.statusRendered',
  failed: 'workbench.videoDraft.statusFailed',
}

const statusLabel = (status: string) =>
  STATUS_I18N[status] ? t(STATUS_I18N[status]) : status

const load = async () => {
  errorText.value = ''
  if (!conversationId.value) {
    drafts.value = []
    loading.value = false
    return
  }
  loading.value = true
  try {
    drafts.value = await listVideoDrafts({
      conversation_id: conversationId.value,
      limit: 50,
    })
  } catch (error) {
    drafts.value = []
    errorText.value = getErrorMessage(error, t('workbench.draftList.loadFailed'))
  } finally {
    loading.value = false
  }
}

const openDraft = (draft: VideoDraftPayload) => {
  // 压栈式进入：容器头部出现「返回」，可回到本列表（导航栈协议见 workbench.ts）
  pushWorkbench({ type: 'video_draft', id: draft.draft_id, title: draft.title })
}

const askToCreate = () => {
  emit('compose', t('workbench.draftList.createPrompt'))
}

watch(conversationId, () => void load(), { immediate: true })
</script>

<template>
  <div class="vdl-panel">
    <div class="vdl-toolbar">
      <span class="vdl-count">{{ drafts.length }}</span>
      <button type="button" class="vdl-btn" :disabled="loading" @click="load">
        {{ t('workbench.draftList.refresh') }}
      </button>
    </div>

    <div v-if="!conversationId" class="vdl-empty">
      <p class="vdl-empty-title">{{ t('workbench.draftList.sessionOnlyTitle') }}</p>
      <p class="vdl-empty-hint">{{ t('workbench.draftList.sessionOnly') }}</p>
    </div>

    <p v-else-if="loading" class="vdl-hint">{{ t('workbench.draftList.loading') }}</p>
    <p v-else-if="errorText" class="vdl-hint vdl-hint-error">{{ errorText }}</p>

    <div v-else-if="!drafts.length" class="vdl-empty">
      <p class="vdl-empty-title">{{ t('workbench.draftList.empty') }}</p>
      <p class="vdl-empty-hint">{{ t('workbench.draftList.emptyHint') }}</p>
      <button type="button" class="vdl-btn vdl-btn-primary" @click="askToCreate">
        {{ t('workbench.draftList.create') }}
      </button>
    </div>

    <ul v-else class="vdl-list">
      <li
        v-for="draft in drafts"
        :key="draft.draft_id"
        class="vdl-item"
        @click="openDraft(draft)"
      >
        <div class="vdl-item-head">
          <span class="vdl-item-title" :title="draft.title">{{ draft.title }}</span>
          <span class="vdl-item-status" :data-status="draft.status">
            {{ statusLabel(draft.status) }}
          </span>
        </div>
        <div class="vdl-item-summary">{{ draft.summary }}</div>
        <div class="vdl-item-meta">v{{ draft.version }}</div>
      </li>
    </ul>
  </div>
</template>

<style scoped>
/* ZCode 风（2026-10-19）：中性表面 + 细分隔线 + 小圆角 + 点式状态；主题色仅强调 */
.vdl-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  overflow-y: auto;
  height: 100%;
  min-height: 0;
}
.vdl-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex: none;
}
.vdl-count { font-size: 11.5px; color: var(--aicss-text-3, #9ca3af); }
.vdl-btn {
  padding: 3px 9px;
  font-size: 11.5px;
  border-radius: 5px;
  border: 1px solid rgba(15, 23, 42, 0.1);
  background: #fff;
  color: var(--aicss-text-2, #6b7280);
  cursor: pointer;
  transition:
    background 0.15s ease,
    border-color 0.15s ease;
}
.vdl-btn:hover:not(:disabled) {
  background: rgba(15, 23, 42, 0.04);
  border-color: rgba(15, 23, 42, 0.16);
  color: var(--aicss-text, #111827);
}
.vdl-btn:disabled { opacity: 0.45; cursor: not-allowed; }
.vdl-btn-primary {
  background: var(--aicss-accent, #2d6bff);
  border-color: var(--aicss-accent, #2d6bff);
  color: #fff;
}
.vdl-btn-primary:hover:not(:disabled) {
  background: var(--aicss-accent, #2d6bff);
  border-color: var(--aicss-accent, #2d6bff);
  filter: brightness(1.06);
}
.vdl-hint { font-size: 12px; color: var(--aicss-text-2, #6b7280); }
.vdl-hint-error { color: var(--aicss-danger, #dc2626); }
.vdl-empty {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  padding: 18px 14px;
  border: 1px dashed rgba(15, 23, 42, 0.12);
  border-radius: 8px;
}
.vdl-empty-title { margin: 0; font-size: 12.5px; font-weight: 600; color: var(--aicss-text, #111827); }
.vdl-empty-hint {
  margin: 0 0 6px;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--aicss-text-3, #9ca3af);
}
.vdl-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.vdl-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 9px 10px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 8px;
  background: #fff;
  cursor: pointer;
  transition:
    border-color 0.15s ease,
    background 0.15s ease;
}
.vdl-item:hover {
  border-color: rgba(45, 107, 255, 0.35);
  background: #fafbff;
}
.vdl-item-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.vdl-item-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--aicss-text, #111827);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.vdl-item-status {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
  font-size: 10.5px;
  color: var(--aicss-text-3, #9ca3af);
}
.vdl-item-status::before {
  content: '';
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.85;
}
.vdl-item-status[data-status='rendering'] { color: var(--aicss-accent, #2d6bff); }
.vdl-item-status[data-status='rendered'] { color: #16a34a; }
.vdl-item-status[data-status='failed'] { color: #dc2626; }
.vdl-item-summary {
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--aicss-text-2, #6b7280);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.vdl-item-meta { font-size: 10.5px; color: var(--aicss-text-3, #9ca3af); }
</style>
