<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { getErrorMessage } from '@/shared/utils/error'
import {
  createCliProvider,
  type CliProviderPayload,
  type CliToolSpec,
} from '@/admin/services/admin-cli'
import { CLI_ECHO_EXAMPLE } from '@/admin/views/cli/cli-examples'

const props = defineProps<{
  visible: boolean
  /** 已存在的 CLI 名称：重名直接跳过，避免覆盖线上配置 */
  existingNames: string[]
}>()
const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
  (e: 'imported'): void
}>()

const { t } = useI18n()

const jsonText = ref('')
const emptyFormModel = {}
const importing = ref(false)
const resultLines = ref<string[]>([])
const fileInput = ref<HTMLInputElement | null>(null)

interface ParsedItem {
  name: string
  payload: CliProviderPayload | null
  toolCount: number
  error: string
}

const MAX_FILE_BYTES = 1024 * 1024

const normalizeOne = (raw: unknown, index: number): ParsedItem => {
  const fail = (reason: string): ParsedItem => ({
    name: `#${index + 1}`,
    payload: null,
    toolCount: 0,
    error: reason,
  })
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return fail('not an object')
  const obj = raw as Record<string, unknown>
  const name = String(obj.name ?? '').trim()
  const command = String(obj.command ?? '').trim()
  if (!name) return fail(t('admin.adminCli.importModal.missingField', { index: index + 1, field: 'name' }))
  if (!command) {
    return { name, payload: null, toolCount: 0, error: t('admin.adminCli.importModal.missingField', { index: index + 1, field: 'command' }) }
  }
  const schema = obj.tool_schema
  if (!schema || typeof schema !== 'object' || Array.isArray(schema) || !Object.keys(schema as object).length) {
    return { name, payload: null, toolCount: 0, error: t('admin.adminCli.modal.schemaRequired') }
  }
  const toolSchema: Record<string, CliToolSpec> = {}
  for (const [toolId, spec] of Object.entries(schema as Record<string, unknown>)) {
    if (!toolId.trim()) return { name, payload: null, toolCount: 0, error: t('admin.adminCli.modal.toolIdRequired') }
    if (!spec || typeof spec !== 'object' || Array.isArray(spec)) {
      return { name, payload: null, toolCount: 0, error: t('admin.adminCli.modal.toolDescRequired') }
    }
    const definition = spec as CliToolSpec
    toolSchema[toolId.trim()] = {
      description: String(definition.description ?? '').trim(),
      parameters: (definition.parameters as Record<string, unknown>) ?? {},
    }
  }
  const args = Array.isArray(obj.args) ? obj.args.map((item) => String(item)) : []
  const keywords = Array.isArray(obj.task_keywords) ? obj.task_keywords.map((item) => String(item)) : []
  const env =
    obj.env && typeof obj.env === 'object' && !Array.isArray(obj.env)
      ? Object.fromEntries(
          Object.entries(obj.env as Record<string, unknown>).map(([key, value]) => [key, String(value)]),
        )
      : undefined
  return {
    name,
    toolCount: Object.keys(toolSchema).length,
    error: '',
    payload: {
      name,
      label: String(obj.label ?? '').trim(),
      description: String(obj.description ?? '').trim(),
      category: String(obj.category ?? '').trim() || 'other',
      command,
      args,
      tool_schema: toolSchema,
      task_keywords: keywords,
      timeout_seconds: Number(obj.timeout_seconds) > 0 ? Number(obj.timeout_seconds) : 30,
      enabled: obj.enabled === undefined ? true : Boolean(obj.enabled),
      ...(env ? { env } : {}),
    },
  }
}

const parsed = computed<{ items: ParsedItem[]; parseError: string }>(() => {
  const text = jsonText.value.trim()
  if (!text) return { items: [], parseError: '' }
  let data: unknown
  try {
    data = JSON.parse(text)
  } catch (error) {
    return { items: [], parseError: t('admin.adminCli.importModal.invalidJson', { message: getErrorMessage(error, 'Unexpected token') }) }
  }
  const list = Array.isArray(data)
    ? data
    : data && typeof data === 'object' && Array.isArray((data as { items?: unknown }).items)
      ? ((data as { items: unknown[] }).items)
      : [data]
  return { items: list.map((raw, index) => normalizeOne(raw, index)), parseError: '' }
})

const validItems = computed(() => parsed.value.items.filter((item) => item.payload))
const invalidItems = computed(() => parsed.value.items.filter((item) => !item.payload))
const existingSet = computed(() => new Set(props.existingNames.map((name) => name.trim())))

const canImport = computed(
  () => !importing.value && validItems.value.length > 0 && parsed.value.items.length === validItems.value.length,
)

const reset = () => {
  jsonText.value = ''
  resultLines.value = []
}

watch(
  () => props.visible,
  (visible) => {
    if (visible) reset()
  },
)

const fillTemplate = () => {
  jsonText.value = JSON.stringify(CLI_ECHO_EXAMPLE, null, 2)
  resultLines.value = []
}

const triggerUpload = () => fileInput.value?.click()

const handleFile = async (event: Event) => {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  if (!/\.json$/i.test(file.name)) {
    Message.warning(t('admin.adminCli.importModal.noFile'))
    return
  }
  if (file.size > MAX_FILE_BYTES) {
    Message.warning(t('admin.adminCli.importModal.fileTooLarge'))
    return
  }
  jsonText.value = await file.text()
  resultLines.value = []
}

const runImport = async () => {
  if (!parsed.value.items.length) {
    Message.warning(t('admin.adminCli.importModal.emptyJson'))
    return
  }
  if (invalidItems.value.length) {
    Message.warning(
      t('admin.adminCli.importModal.invalidCount', { count: invalidItems.value.length }),
    )
    return
  }
  importing.value = true
  resultLines.value = []
  let created = 0
  let skipped = 0
  try {
    for (const item of validItems.value) {
      if (!item.payload) continue
      if (existingSet.value.has(item.name)) {
        skipped += 1
        resultLines.value.push(t('admin.adminCli.importModal.skippedExists', { name: item.name }))
        continue
      }
      try {
        await createCliProvider(item.payload)
        created += 1
      } catch (error) {
        skipped += 1
        resultLines.value.push(
          t('admin.adminCli.importModal.skippedInvalid', { name: item.name }) +
            ` — ${getErrorMessage(error, t('admin.adminCli.importModal.failed'))}`,
        )
      }
    }
    Message.success(t('admin.adminCli.importModal.result', { created, skipped }))
    emit('imported')
    if (!skipped) emit('update:visible', false)
  } finally {
    importing.value = false
  }
}
</script>

<template>
  <a-modal
    :visible="visible"
    :title="t('admin.adminCli.importModal.title')"
    :width="760"
    :footer="false"
    @cancel="emit('update:visible', false)"
  >
    <p class="hint">{{ t('admin.adminCli.importModal.hint') }}</p>

    <a-form :model="emptyFormModel" layout="vertical">
      <a-form-item :label="t('admin.adminCli.importModal.jsonLabel')">
        <a-textarea
          v-model="jsonText"
          data-test="import-json"
          :rows="12"
          :placeholder="t('admin.adminCli.importModal.jsonPlaceholder')"
        />
      </a-form-item>
    </a-form>

    <div class="toolbar">
      <button type="button" class="ghost-btn" @click="triggerUpload">
        {{ t('admin.adminCli.importModal.upload') }}
      </button>
      <button type="button" class="ghost-btn" @click="fillTemplate">
        {{ t('admin.adminCli.importModal.template') }}
      </button>
      <input ref="fileInput" type="file" accept=".json,application/json" class="hidden" @change="handleFile" />
    </div>

    <p v-if="parsed.parseError" class="error-text">{{ parsed.parseError }}</p>

    <template v-else-if="parsed.items.length">
      <h4 class="preview-title">
        {{ t('admin.adminCli.importModal.previewTitle', { count: parsed.items.length }) }}
      </h4>
      <div class="preview-list">
        <div v-for="(item, index) in parsed.items" :key="index" class="preview-row">
          <span class="preview-name">{{ item.name }}</span>
          <span v-if="item.payload" class="preview-meta">
            {{ item.payload.command }} ·
            {{ t('admin.adminCli.importModal.previewTools', { count: item.toolCount }) }}
            <span v-if="existingSet.has(item.name)" class="skip-tag">
              {{ t('admin.adminCli.importModal.skippedExists', { name: item.name }) }}
            </span>
          </span>
          <span v-else class="preview-error">
            {{ t('admin.adminCli.importModal.previewInvalid', { reason: item.error }) }}
          </span>
        </div>
      </div>
    </template>

    <ul v-if="resultLines.length" class="result-list">
      <li v-for="(line, index) in resultLines" :key="index">{{ line }}</li>
    </ul>

    <div class="footer-bar">
      <button type="button" class="cancel-btn" @click="emit('update:visible', false)">
        {{ t('admin.adminCli.modal.cancel') }}
      </button>
      <button type="button" class="save-btn" :disabled="!canImport" @click="runImport">
        {{ importing ? t('admin.adminCli.importModal.importing') : t('admin.adminCli.importModal.action') }}
      </button>
    </div>
  </a-modal>
</template>

<style scoped>
.hint {
  font-size: 13px;
  color: #4e5969;
  margin-bottom: 12px;
  line-height: 1.6;
}
.toolbar {
  display: flex;
  gap: 8px;
  margin-bottom: 8px;
}
.ghost-btn {
  padding: 4px 12px;
  border: 1px solid #e5e6eb;
  border-radius: 4px;
  font-size: 13px;
  color: #1d2129;
}
.hidden {
  display: none;
}
.error-text {
  color: #f53f3f;
  font-size: 13px;
}
.preview-title {
  font-size: 13px;
  font-weight: 600;
  margin: 10px 0 6px;
}
.preview-list {
  border: 1px solid #f2f3f5;
  border-radius: 6px;
  max-height: 220px;
  overflow-y: auto;
}
.preview-row {
  display: flex;
  gap: 10px;
  align-items: center;
  padding: 6px 10px;
  border-bottom: 1px solid #f7f8fa;
  font-size: 13px;
}
.preview-row:last-child {
  border-bottom: none;
}
.preview-name {
  font-weight: 500;
  min-width: 140px;
}
.preview-meta {
  color: #4e5969;
}
.skip-tag {
  margin-left: 8px;
  color: #ff7d00;
}
.preview-error {
  color: #f53f3f;
}
.result-list {
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: 12px;
  color: #4e5969;
}
.footer-bar {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 16px;
}
.save-btn {
  background: #165dff;
  color: #fff;
  padding: 6px 16px;
  border-radius: 4px;
}
.save-btn:disabled {
  opacity: 0.5;
}
.cancel-btn {
  padding: 6px 16px;
  border: 1px solid #e5e6eb;
  border-radius: 4px;
}
</style>
