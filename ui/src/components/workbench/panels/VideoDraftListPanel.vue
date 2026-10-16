<script setup lang="ts">
/**
 * 工作台「我的草稿」列表（工作台首页作业面）。
 *
 * 为什么需要（2026-10-16 用户实测反馈）：工作台此前只有「工具声明 → 自动打开」
 * 一条入口，payload 是内存态——刷新页面 / 从未触发过草稿时，右侧**连入口都没有**。
 * 本作业面是常驻入口（右下角浮标）在无作业面可恢复时的落点：列出最近草稿，
 * 点开即切换到时间轴作业面；空态给引导话术（一键把指令填进对话输入框）。
 */
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { getErrorMessage } from '@/utils/error'
import { listVideoDrafts, type VideoDraftPayload } from '@/services/video-drafts'
import { pushWorkbench } from '@/views/shared/workbench'

const emit = defineEmits<{ (e: 'compose', text: string): void }>()
const { t } = useI18n()

const drafts = ref<VideoDraftPayload[]>([])
const loading = ref(false)
const errorText = ref('')

const STATUS_I18N: Record<string, string> = {
  draft: 'workbench.videoDraft.statusDraft',
  rendering: 'workbench.videoDraft.statusRendering',
  rendered: 'workbench.videoDraft.statusRendered',
  failed: 'workbench.videoDraft.statusFailed',
}

const statusLabel = (status: string) =>
  STATUS_I18N[status] ? t(STATUS_I18N[status]) : status

const load = async () => {
  loading.value = true
  errorText.value = ''
  try {
    drafts.value = await listVideoDrafts({ limit: 50 })
  } catch (error) {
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

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="vdl-panel">
    <div class="vdl-toolbar">
      <span class="vdl-count">{{ drafts.length }}</span>
      <button type="button" class="vdl-btn" :disabled="loading" @click="load">
        {{ t('workbench.draftList.refresh') }}
      </button>
    </div>

    <p v-if="loading" class="vdl-hint">{{ t('workbench.draftList.loading') }}</p>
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
.vdl-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px;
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

.vdl-count {
  font-size: 12.5px;
  color: var(--aicss-text-secondary, #6b7280);
}

.vdl-btn {
  padding: 5px 12px;
  font-size: 12.5px;
  border-radius: 6px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  cursor: pointer;
}

.vdl-btn:hover:not(:disabled) {
  border-color: var(--aicss-accent, #2d6bff);
  color: var(--aicss-accent, #2d6bff);
}

.vdl-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.vdl-btn-primary {
  border-color: var(--aicss-accent, #2d6bff);
  background: var(--aicss-accent, #2d6bff);
  color: #fff;
}

.vdl-btn-primary:hover:not(:disabled) {
  color: #fff;
  opacity: 0.9;
}

.vdl-hint {
  font-size: 13px;
  color: var(--aicss-text-secondary, #6b7280);
}

.vdl-hint-error {
  color: var(--aicss-danger, #e5484d);
}

.vdl-empty {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  padding: 24px 18px;
  border: 1px dashed var(--aicss-border, #e5e7eb);
  border-radius: 12px;
}

.vdl-empty-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--aicss-text, #111827);
}

.vdl-empty-hint {
  margin: 0 0 8px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--aicss-text-secondary, #6b7280);
}

.vdl-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.vdl-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 12px;
  background: var(--aicss-card, #fff);
  cursor: pointer;
  transition:
    border-color 0.15s ease,
    background 0.15s ease;
}

.vdl-item:hover {
  border-color: var(--aicss-accent, #2d6bff);
  background: var(--aicss-surface-2, #f8fafc);
}

.vdl-item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.vdl-item-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--aicss-text, #111827);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.vdl-item-status {
  flex: none;
  font-size: 11.5px;
  padding: 2px 9px;
  border-radius: 999px;
  background: var(--aicss-fill-2, #f3f4f6);
  color: var(--aicss-text-secondary, #6b7280);
}

.vdl-item-status[data-status='rendering'] {
  background: var(--aicss-info-bg, #eff6ff);
  color: var(--aicss-accent, #2d6bff);
}

.vdl-item-status[data-status='rendered'] {
  background: var(--aicss-success-bg, #ecfdf5);
  color: var(--aicss-success, #16a34a);
}

.vdl-item-status[data-status='failed'] {
  background: var(--aicss-danger-bg, #fef2f2);
  color: var(--aicss-danger, #e5484d);
}

.vdl-item-summary {
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--aicss-text-secondary, #6b7280);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.vdl-item-meta {
  font-size: 12px;
  color: var(--aicss-text-tertiary, #9ca3af);
}
</style>
