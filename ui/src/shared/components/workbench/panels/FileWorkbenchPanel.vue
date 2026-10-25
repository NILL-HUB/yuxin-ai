<script setup lang="ts">
/**
 * 文件作业面：文档 / 表格 / PPT / PDF / 文本 / 音视频 在工作台里预览与编辑。
 *
 * - 预览：复用 `FilePreviewPanel`（docx/xlsx/pptx/pdf 走 @vue-office，图片/音视频原生标签）。
 * - 编辑（双快照，2026-10-19）：
 *   · 文本类 → 面板内 textarea；
 *   · xlsx → 自研表格可视化编辑器（SpreadsheetEditor）；pptx → 自研幻灯片编辑器（SlidesEditor）
 *     —— 两者保存时提交结构化 ops，由后端 DocumentEditService 应用（与「让小钰改」同一引擎）；
 *   · 原始版本由后端首次编辑时自动留存一版，可「恢复原始版本」；`base_version` 乐观锁防覆盖。
 * - 让小钰改：emit compose（WorkbenchPanel 转发 → WorkbenchDock 交接；同页填输入框、
 *   跨页跳回对话页预填），与视频草稿同一范式。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { Message } from '@arco-design/web-vue'
import FilePreviewPanel from '@/shared/components/FilePreviewPanel.vue'
import SpreadsheetEditor from '@/shared/components/workbench/editors/SpreadsheetEditor.vue'
import SlidesEditor from '@/shared/components/workbench/editors/SlidesEditor.vue'
import DocxEditor from '@/shared/components/workbench/editors/DocxEditor.vue'
import PdfEditor from '@/shared/components/workbench/editors/PdfEditor.vue'
import {
  applyFileCenterOps,
  getFileCenterStructure,
  restoreFileCenterOriginal,
  saveFileCenterContent,
} from '@/shared/services/file-center'
import { getErrorMessage } from '@/shared/utils/error'
import type { WorkbenchPayload } from '@/shared/views/workbench'
import { resolvePreviewSource, type PreviewSource } from './shared'

const props = defineProps<{ payload: WorkbenchPayload }>()
const emit = defineEmits<{ (e: 'compose', text: string): void }>()
const { t } = useI18n()
const router = useRouter()

const source = ref<PreviewSource | null>(null)
const loading = ref(false)
const errorText = ref('')

type EditorMode = '' | 'text' | 'spreadsheet' | 'slides' | 'docx' | 'pdf'
const editorMode = ref<EditorMode>('')
const structureData = ref<Record<string, unknown> | null>(null)
const structureBaseVersion = ref('')
const loadingStructure = ref(false)

// 可在工作台内直接编辑的文本扩展名（与后端 FileCenterService._TEXT_EDIT_EXTS 同源）
const TEXT_EDIT_EXTS = [
  'txt', 'md', 'markdown', 'json', 'csv', 'log', 'yaml', 'yml', 'xml',
  'html', 'htm', 'js', 'ts', 'py', 'java', 'go', 'sql', 'sh', 'css',
]
const VISUAL_EDIT_EXTS = ['xlsx', 'pptx', 'docx', 'pdf']

const editContent = ref('')
const saving = ref(false)
const restoring = ref(false)
const baseVersion = ref('')

const extension = computed(() => String(source.value?.extension || '').toLowerCase())
const editable = computed(() => {
  if (!props.payload.entry_id) return false
  return TEXT_EDIT_EXTS.includes(extension.value) || VISUAL_EDIT_EXTS.includes(extension.value)
})

const load = async () => {
  loading.value = true
  errorText.value = ''
  source.value = null
  try {
    source.value = await resolvePreviewSource(props.payload)
    baseVersion.value = String(props.payload.upload_file_id || '')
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

const enterEdit = async () => {
  if (!source.value) return
  if (VISUAL_EDIT_EXTS.includes(extension.value)) {
    const entryId = String(props.payload.entry_id || '')
    if (!entryId) return
    loadingStructure.value = true
    try {
      const data = await getFileCenterStructure(entryId)
      structureData.value = data.structure
      structureBaseVersion.value = data.base_version
      if (extension.value === 'xlsx') editorMode.value = 'spreadsheet'
      else if (extension.value === 'pptx') editorMode.value = 'slides'
      else if (extension.value === 'docx') editorMode.value = 'docx'
      else editorMode.value = 'pdf'
    } catch (error) {
      Message.error(getErrorMessage(error, t('workbench.file.loadFailed')))
    } finally {
      loadingStructure.value = false
    }
    return
  }
  try {
    const response = await fetch(source.value.url)
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const text = await response.text()
    if (text.length > 5_000_000) {
      Message.warning(t('workbench.file.tooLargeToEdit'))
      return
    }
    editContent.value = text
    baseVersion.value = String(props.payload.upload_file_id || '')
    editorMode.value = 'text'
  } catch (error) {
    Message.error(getErrorMessage(error, t('workbench.file.loadFailed')))
  }
}

const cancelEdit = () => {
  editorMode.value = ''
  editContent.value = ''
  structureData.value = null
  structureBaseVersion.value = ''
}

const applyEditResult = (result: {
  url: string
  name?: string
  extension?: string
  upload_file_id: string
}) => {
  source.value = {
    url: result.url,
    name: result.name || source.value?.name || '',
    extension: result.extension || source.value?.extension || '',
  }
  baseVersion.value = result.upload_file_id
  structureBaseVersion.value = result.upload_file_id
  editorMode.value = ''
  editContent.value = ''
  structureData.value = null
}

const saveEdit = async () => {
  const entryId = String(props.payload.entry_id || '')
  if (!entryId || saving.value) return
  saving.value = true
  try {
    const result = await saveFileCenterContent(entryId, {
      content: editContent.value,
      base_version: baseVersion.value,
    })
    applyEditResult(result)
    Message.success(t('workbench.file.saved'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('workbench.file.saveConflict')))
  } finally {
    saving.value = false
  }
}

/** 可视化编辑器保存：把改动 diff 出的结构化 ops 交给后端应用（与 edit_document 同一引擎） */
const applyOps = async (ops: Record<string, unknown>[]) => {
  const entryId = String(props.payload.entry_id || '')
  if (!entryId || saving.value) return
  saving.value = true
  try {
    const result = await applyFileCenterOps(entryId, {
      base_version: structureBaseVersion.value || baseVersion.value,
      ops,
    })
    applyEditResult(result)
    Message.success(t('workbench.file.saved'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('workbench.file.saveConflict')))
  } finally {
    saving.value = false
  }
}

const restoreOriginal = async () => {
  const entryId = String(props.payload.entry_id || '')
  if (!entryId || restoring.value) return
  restoring.value = true
  try {
    const result = await restoreFileCenterOriginal(entryId)
    applyEditResult(result)
    Message.success(t('workbench.file.restored'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('workbench.file.restoreFailed')))
  } finally {
    restoring.value = false
  }
}

/** 「让小钰改」：把带文件名的指令交给宿主预填主输入框（与视频草稿同范式） */
const askAgent = () => {
  const name = source.value?.name || props.payload.title || ''
  emit('compose', t('workbench.file.askTemplate', { name }))
}
</script>

<template>
  <div class="file-panel">
    <div class="file-toolbar">
      <span class="file-name" :title="source?.name || props.payload.title">
        {{ source?.name || props.payload.title || t('workbench.panels.file') }}
      </span>
      <span v-if="source?.extension" class="file-ext">{{ source.extension.toUpperCase() }}</span>
      <template v-if="editorMode === 'text'">
        <button
          type="button"
          class="file-btn file-btn-primary"
          :disabled="saving"
          @click="saveEdit"
        >
          {{ saving ? t('workbench.file.saving') : t('workbench.file.save') }}
        </button>
        <button type="button" class="file-btn" :disabled="saving" @click="cancelEdit">
          {{ t('common.cancel') }}
        </button>
        <button type="button" class="file-btn" :disabled="restoring" @click="restoreOriginal">
          {{ restoring ? t('workbench.file.restoring') : t('workbench.file.restoreOriginal') }}
        </button>
      </template>
      <template v-else-if="editorMode !== ''">
        <button type="button" class="file-btn" :disabled="restoring" @click="restoreOriginal">
          {{ restoring ? t('workbench.file.restoring') : t('workbench.file.restoreOriginal') }}
        </button>
      </template>
      <template v-else>
        <button v-if="editable" type="button" class="file-btn" @click="enterEdit">
          {{ t('workbench.file.edit') }}
        </button>
        <button v-if="source" type="button" class="file-btn" @click="askAgent">
          {{ t('workbench.file.ask') }}
        </button>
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
      </template>
    </div>
    <div class="file-body">
      <p v-if="loading" class="file-hint">{{ t('workbench.file.loading') }}</p>
      <p v-else-if="errorText" class="file-hint file-hint-error">{{ errorText }}</p>
      <p v-else-if="loadingStructure" class="file-hint">{{ t('workbench.file.loading') }}</p>
      <SpreadsheetEditor
        v-else-if="editorMode === 'spreadsheet' && structureData"
        :structure="structureData"
        :saving="saving"
        @save="applyOps"
        @cancel="cancelEdit"
      />
      <SlidesEditor
        v-else-if="editorMode === 'slides' && structureData"
        :structure="structureData"
        :saving="saving"
        @save="applyOps"
        @cancel="cancelEdit"
      />
      <DocxEditor
        v-else-if="editorMode === 'docx' && structureData"
        :structure="structureData"
        :saving="saving"
        @save="applyOps"
        @cancel="cancelEdit"
      />
      <PdfEditor
        v-else-if="editorMode === 'pdf' && structureData"
        :structure="structureData"
        :url="source?.url || ''"
        :saving="saving"
        @save="applyOps"
        @cancel="cancelEdit"
      />
      <textarea
        v-else-if="editorMode === 'text'"
        v-model="editContent"
        class="file-editor"
        spellcheck="false"
        data-test="file-editor"
      />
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
  flex-wrap: wrap;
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
.file-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.file-btn-primary {
  border-color: var(--aicss-accent, #2d6bff);
  background: var(--aicss-accent, #2d6bff);
  color: #fff;
}
.file-btn-primary:hover {
  background: var(--aicss-accent, #2d6bff);
  opacity: 0.92;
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
.file-editor {
  width: 100%;
  resize: none;
  padding: 12px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 8px;
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-family: var(--aicss-font-mono, ui-monospace);
  font-size: 12.5px;
  line-height: 1.6;
  outline: none;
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
