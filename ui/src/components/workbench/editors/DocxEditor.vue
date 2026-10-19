<script setup lang="ts">
/**
 * Word 文档可视化编辑器（docx）——自研扩展包（2026-10-19）。
 *
 * 交互基准：docx-preview 的段落/表格模型 + 普通富文本编辑的「段落级编辑」——列表化
 * 渲染段落（保留原段落样式，编辑即整段替换）与表格单元格，可追加新段落。
 * 保存不生成二进制：diff 成结构化 ops（set_paragraph / set_table_cell /
 * append_paragraph），由后端 python-docx 应用（与「让小钰改」同一引擎、同一版本链）。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

type DocxParagraph = { index: number; style?: string; text: string }
type DocxTable = {
  index: number
  row_count: number
  column_count: number
  rows: string[][]
}

const props = defineProps<{
  structure: { paragraphs?: DocxParagraph[]; tables?: DocxTable[]; truncated?: boolean }
  saving?: boolean
}>()
const emit = defineEmits<{
  (e: 'save', ops: Record<string, unknown>[]): void
  (e: 'cancel'): void
}>()

const { t } = useI18n()

const paragraphs = computed<DocxParagraph[]>(() => props.structure.paragraphs || [])
const tables = computed<DocxTable[]>(() => props.structure.tables || [])

/** 段落改动：key = 原始段落 index */
const paragraphEdits = ref<Record<number, string>>({})
/** 表格单元格改动：key = `${tableIndex}:${row}:${col}` */
const tableEdits = ref<Record<string, string>>({})
/** 追加段落（新段落文本列表） */
const newParagraphs = ref<string[]>([])

const paragraphText = (paragraph: DocxParagraph): string =>
  paragraphEdits.value[paragraph.index] ?? paragraph.text

const updateParagraph = (index: number, value: string) => {
  paragraphEdits.value = { ...paragraphEdits.value, [index]: value }
}

const cellValue = (tableIndex: number, row: number, col: number): string => {
  const key = `${tableIndex}:${row}:${col}`
  const dirty = tableEdits.value[key]
  if (dirty !== undefined) return dirty
  const table = tables.value.find((item) => item.index === tableIndex)
  return table?.rows?.[row]?.[col] ?? ''
}

const updateCell = (tableIndex: number, row: number, col: number, value: string) => {
  tableEdits.value = {
    ...tableEdits.value,
    [`${tableIndex}:${row}:${col}`]: value,
  }
}

const addParagraph = () => {
  newParagraphs.value = [...newParagraphs.value, '']
}

const updateNewParagraph = (index: number, value: string) => {
  newParagraphs.value = newParagraphs.value.map((text, idx) =>
    idx === index ? value : text,
  )
}

const removeNewParagraph = (index: number) => {
  newParagraphs.value = newParagraphs.value.filter((_, idx) => idx !== index)
}

const dirtyCount = computed(
  () =>
    Object.keys(paragraphEdits.value).length +
    Object.keys(tableEdits.value).length +
    newParagraphs.value.filter((text) => text.trim()).length,
)

const buildOps = (): Record<string, unknown>[] => {
  const ops: Record<string, unknown>[] = []
  for (const [indexRaw, text] of Object.entries(paragraphEdits.value)) {
    const paragraph = paragraphs.value.find((item) => item.index === Number(indexRaw))
    if (!paragraph || text === paragraph.text) continue
    ops.push({ op: 'set_paragraph', index: Number(indexRaw), text })
  }
  for (const [key, text] of Object.entries(tableEdits.value)) {
    const [tableIndex, row, col] = key.split(':').map(Number)
    ops.push({ op: 'set_table_cell', table_index: tableIndex, row, col, text })
  }
  for (const text of newParagraphs.value) {
    const normalized = text.trim()
    if (normalized) ops.push({ op: 'append_paragraph', text: normalized })
  }
  return ops
}

const submit = () => {
  if (props.saving) return
  const ops = buildOps()
  if (!ops.length) {
    emit('cancel')
    return
  }
  emit('save', ops)
}
</script>

<template>
  <div class="docx-editor" data-test="docx-editor">
    <div class="docx-toolbar">
      <span v-if="dirtyCount" class="docx-dirty">
        {{ t('workbench.docx.dirty', { count: dirtyCount }) }}
      </span>
      <span class="docx-spacer" />
      <button
        type="button"
        class="docx-btn primary"
        :disabled="saving"
        data-test="docx-save"
        @click="submit"
      >
        {{ saving ? t('workbench.docx.saving') : t('workbench.docx.save') }}
      </button>
      <button type="button" class="docx-btn" :disabled="saving" @click="emit('cancel')">
        {{ t('workbench.docx.cancel') }}
      </button>
    </div>
    <p v-if="structure.truncated" class="docx-hint">
      {{ t('workbench.docx.truncated') }}
    </p>
    <div class="docx-body">
      <section v-if="paragraphs.length" class="docx-section">
        <div class="docx-section-title">{{ t('workbench.docx.paragraphs') }}</div>
        <div v-for="paragraph in paragraphs" :key="paragraph.index" class="docx-paragraph">
          <span v-if="paragraph.style" class="docx-style">{{ paragraph.style }}</span>
          <textarea
            :value="paragraphText(paragraph)"
            rows="2"
            data-test="docx-paragraph-input"
            @input="updateParagraph(paragraph.index, ($event.target as HTMLTextAreaElement).value)"
          />
        </div>
      </section>

      <section v-for="table in tables" :key="`table-${table.index}`" class="docx-section">
        <div class="docx-section-title">
          {{ t('workbench.docx.tables') }} #{{ table.index + 1 }}
        </div>
        <div class="docx-table-wrap">
          <table class="docx-table">
            <tbody>
              <tr v-for="row in table.row_count" :key="row">
                <td v-for="col in table.column_count" :key="col">
                  <input
                    :value="cellValue(table.index, row - 1, col - 1)"
                    type="text"
                    data-test="docx-cell-input"
                    @input="
                      updateCell(
                        table.index,
                        row - 1,
                        col - 1,
                        ($event.target as HTMLInputElement).value,
                      )
                    "
                  />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="docx-section">
        <div class="docx-section-title">{{ t('workbench.docx.addParagraph') }}</div>
        <div v-for="(text, index) in newParagraphs" :key="`new-${index}`" class="docx-paragraph">
          <textarea
            :value="text"
            rows="2"
            :placeholder="t('workbench.docx.newParagraphPlaceholder')"
            @input="updateNewParagraph(index, ($event.target as HTMLTextAreaElement).value)"
          />
          <button type="button" class="docx-btn" @click="removeNewParagraph(index)">
            {{ t('workbench.docx.remove') }}
          </button>
        </div>
        <button type="button" class="docx-btn" @click="addParagraph">
          {{ t('workbench.docx.addParagraph') }}
        </button>
      </section>

      <p v-if="!paragraphs.length && !tables.length" class="docx-hint">
        {{ t('workbench.docx.empty') }}
      </p>
    </div>
  </div>
</template>

<style scoped>
.docx-editor {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}
.docx-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 2px 8px;
  flex: none;
  flex-wrap: wrap;
}
.docx-spacer {
  flex: 1;
}
.docx-dirty {
  font-size: 11.5px;
  color: var(--aicss-accent-text, #2d6bff);
}
.docx-btn {
  padding: 3px 10px;
  border-radius: 8px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 12px;
  cursor: pointer;
}
.docx-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.docx-btn.primary {
  border-color: var(--aicss-accent, #2d6bff);
  background: var(--aicss-accent, #2d6bff);
  color: #fff;
}
.docx-hint {
  margin: 0 0 6px;
  font-size: 12px;
  color: var(--aicss-text-2, #6b7280);
}
.docx-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.docx-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.docx-section-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-text-2, #6b7280);
}
.docx-paragraph {
  display: flex;
  gap: 8px;
  align-items: flex-start;
}
.docx-style {
  flex: none;
  margin-top: 6px;
  font-size: 10.5px;
  color: var(--aicss-text-2, #6b7280);
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 6px;
  padding: 1px 6px;
  white-space: nowrap;
}
.docx-paragraph textarea {
  flex: 1;
  min-width: 0;
  resize: vertical;
  padding: 6px 8px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 8px;
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 12.5px;
  line-height: 1.6;
  outline: none;
}
.docx-table-wrap {
  overflow: auto;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 8px;
}
.docx-table {
  border-collapse: collapse;
  width: 100%;
  font-size: 12px;
}
.docx-table td {
  border: 1px solid var(--aicss-border, #e5e7eb);
  padding: 0;
  min-width: 96px;
}
.docx-table input {
  width: 100%;
  padding: 4px 6px;
  border: none;
  background: transparent;
  color: var(--aicss-text, #111827);
  font-size: 12px;
  outline: none;
}
</style>
