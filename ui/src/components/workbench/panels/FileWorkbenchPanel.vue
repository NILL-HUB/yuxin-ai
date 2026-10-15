<script setup lang="ts">
/**
 * 文件作业面：文档 / 表格 / PPT / PDF / 文本 / 音视频 在工作台里预览。
 *
 * 复用 `FilePreviewPanel`（docx/xlsx/pptx/pdf 走 @vue-office，图片/音视频原生标签），
 * 补工作台所需的工具条（文件名 / 类型 / 下载 / 去文件中心）与撑满布局（fill 模式）。
 */
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import FilePreviewPanel from '@/components/FilePreviewPanel.vue'
import { getErrorMessage } from '@/utils/error'
import type { WorkbenchPayload } from '@/views/shared/workbench'
import { resolvePreviewSource, type PreviewSource } from './shared'

const props = defineProps<{ payload: WorkbenchPayload }>()
const { t } = useI18n()
const router = useRouter()

const source = ref<PreviewSource | null>(null)
const loading = ref(false)
const errorText = ref('')

const load = async () => {
  loading.value = true
  errorText.value = ''
  source.value = null
  try {
    source.value = await resolvePreviewSource(props.payload)
    if (!source.value) {
      errorText.value = t('workbench.file.missingSource')
    }
  } catch (error) {
    errorText.value = getErrorMessage(error, t('workbench.file.loadFailed'))
  } finally {
    loading.value = false
  }
}

onMounted(load)
watch(() => props.payload, load)
</script>

<template>
  <div class="file-panel">
    <div class="file-toolbar">
      <span class="file-name" :title="source?.name || props.payload.title">
        {{ source?.name || props.payload.title || t('workbench.panels.file') }}
      </span>
      <span v-if="source?.extension" class="file-ext">{{ source.extension.toUpperCase() }}</span>
      <a
        v-if="source"
        class="file-btn"
        :href="source.url"
        target="_blank"
        rel="noopener"
        download
      >
        {{ t('workbench.file.download') }}
      </a>
      <button type="button" class="file-btn" @click="router.push('/files')">
        {{ t('workbench.file.openCenter') }}
      </button>
    </div>
    <div class="file-body">
      <p v-if="loading" class="file-hint">{{ t('workbench.file.loading') }}</p>
      <p v-else-if="errorText" class="file-hint file-hint-error">{{ errorText }}</p>
      <FilePreviewPanel
        v-else-if="source"
        :url="source.url"
        :name="source.name"
        :extension="source.extension"
        fill
      />
    </div>
  </div>
</template>

<style scoped>
.file-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}
.file-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--aicss-border, #e5e7eb);
  flex: none;
}
.file-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12.5px;
  font-weight: 600;
}
.file-ext {
  font-size: 11px;
  font-family: var(--aicss-font-mono, ui-monospace);
  color: var(--aicss-text-2, #6b7280);
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 6px;
  padding: 1px 6px;
}
.file-btn {
  padding: 3px 10px;
  border-radius: 8px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 12px;
  text-decoration: none;
  cursor: pointer;
}
.file-btn:hover {
  background: var(--aicss-surface-2, #f3f4f6);
}
.file-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: 10px 12px 12px;
}
.file-body > * {
  flex: 1;
  min-height: 0;
}
.file-hint {
  color: var(--aicss-text-2, #6b7280);
  padding: 16px 4px;
  font-size: 12.5px;
}
.file-hint-error {
  color: var(--aicss-danger, #dc2626);
}
</style>
