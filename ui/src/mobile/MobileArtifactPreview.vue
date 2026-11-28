<template>
  <AppModal v-model:visible="visibleModel" :title="title" hide-footer width="94vw">
    <div v-if="artifact" class="m-artifact">
      <div class="m-artifact__preview">
        <FilePreviewPanel
          :url="artifact.url"
          :name="artifact.name"
          :extension="artifact.extension"
          fill
        />
      </div>
      <div class="m-artifact__actions">
        <a class="m-artifact__open" :href="artifact.url" target="_blank" rel="noopener noreferrer">
          {{ t('filePreview.download') }}
        </a>
        <AppButton variant="text" size="small" @click="close">
          {{ t('common.actions.close') }}
        </AppButton>
      </div>
    </div>
  </AppModal>
</template>

<script lang="ts">
/** 供调用方复用的产物形状（移动对话页的预览状态）。 */
export type MobileArtifact = {
  name: string
  url: string
  extension: string
}
</script>

<script setup lang="ts">
/**
 * 移动端产物预览弹窗。
 *
 * AiMessage 在桌面端把「预览」交给右侧工作台；移动壳没有工作台，产物卡片
 * 的预览按钮会空转。本组件用同一套 `FilePreviewPanel`（docx/xlsx/pptx/pdf/
 * 图片/音视频/文本）在弹窗内完成预览，下载仍走原文件地址。
 */
import { computed, defineAsyncComponent } from 'vue'
import { useI18n } from 'vue-i18n'
import AppModal from '@/shared/components/AppModal.vue'
import AppButton from '@/shared/components/AppButton.vue'

// 文件预览面板内含 docx/xlsx/pdf/pptx 渲染库（数 MB），只在用户点「预览」时加载；
// 移动端聊天页与组件窗口首屏不应为它付下载成本。
const FilePreviewPanel = defineAsyncComponent(
  () => import('@/shared/components/FilePreviewPanel.vue'),
)

const props = withDefaults(
  defineProps<{
    visible: boolean
    artifact?: MobileArtifact | null
  }>(),
  { artifact: null },
)

const emit = defineEmits<{ (e: 'update:visible', value: boolean): void }>()
const { t } = useI18n()

const visibleModel = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})

const title = computed(() => props.artifact?.name || t('filePreview.title'))

const close = () => emit('update:visible', false)
</script>

<style scoped>
.m-artifact {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.m-artifact__preview {
  height: 62vh;
  min-height: 220px;
  overflow: hidden;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-surface-2);
}
.m-artifact__actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
}
.m-artifact__open {
  color: var(--aicss-accent-text);
  font-size: 12.5px;
  text-decoration: none;
}
</style>
