<script setup lang="ts">
/**
 * Word 文档可视化编辑器（docx）——自研扩展包（2026-10-19）。
 *
 * 交互基准：docx-preview 的段落/表格模型 + 常规 Word 的段落级编辑与格式工具条：
 * - 段落：文本编辑（保留原段落样式）+ **富文本格式**（对齐 / 粗体 / 斜体 / 下划线 /
 *   颜色 / 字号，作用于整段 run）；
 * - 表格：单元格网格编辑；可追加新段落。
 * 保存不生成二进制：diff 成结构化 ops（set_paragraph / set_paragraph_format /
 * set_table_cell / append_paragraph），由后端 python-docx 应用（与「让小钰改」同引擎）。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

type DocxParagraphFormat = {
  alignment?: string
  bold?: boolean
  italic?: boolean
  underline?: boolean
  color?: string
  size?: number | null
}
type DocxParagraph = { index: number; style?: string; text: string; format?: DocxParagraphFormat }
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

/** 段落文本改动：key = 原始段落 index */
const paragraphEdits = ref<Record<number, string>>({})
/** 段落格式改动（只记用户显式改过的键） */
const formatEdits = ref<Record<number, DocxParagraphFormat>>({})
/** 表格单元格改动 */
const tableEdits = ref<Record<string, string>>({})
/** 追加段落 */
const newParagraphs = ref<string[]>([])

const paragraphText = (paragraph: DocxParagraph): string =>
  paragraphEdits.value[paragraph.index] ?? paragraph.text

const updateParagraph = (index: number, value: string) => {
  paragraphEdits.value = { ...paragraphEdits.value, [index]: value }
}

const formatOf = (paragraph: DocxParagraph): DocxParagraphFormat => ({
  alignment: 'left',
  bold: false,
  italic: false,
  underline: false,
  color: '',
  size: null,
  ...(paragraph.format || {}),
  ...(formatEdits.value[paragraph.index] || {}),
})

const setFormat = (index: number, key: keyof DocxParagraphFormat, value: unknown) => {
  formatEdits.value = {
    ...formatEdits.value,
    [index]: { ...(formatEdits.value[index] || {}), [key]: value },
  }
}

const toggleFormat = (paragraph: DocxParagraph, key: 'bold' | 'italic' | 'underline') => {
  const current = formatOf(paragraph)
  setFormat(paragraph.index, key, !current[key])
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
    Object.keys(formatEdits.value).length +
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
  for (const [indexRaw, patch] of Object.entries(formatEdits.value)) {
    const index = Number(indexRaw)
    const original = paragraphs.value.find((item) => item.index === index)?.format || {}
    const changed: Record<string, unknown> = {}
    for (const [key, value] of Object.entries(patch)) {
      if (value === undefined || value === null || value === '') continue
      if (JSON.stringify(value) !== JSON.stringify((original as Record<string, unknown>)[key])) {
        changed[key] = value
      }
    }
    if (Object.keys(changed).length) {
      ops.push({ op: 'set_paragraph_format', index, ...changed })
    }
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
    <p v-if="structure.truncated" class="docx-hint">{{ t('workbench.docx.truncated') }}</p>
    <div class="docx-body">
      <section v-if="paragraphs.length" class="docx-section">
        <div class="docx-section-title">{{ t('workbench.docx.paragraphs') }}</div>
        <div v-for="paragraph in paragraphs" :key="paragraph.index" class="docx-block">
          <div class="docx-paragraph">
            <span v-if="paragraph.style" class="docx-style">{{ paragraph.style }}</span>
            <textarea
              :value="paragraphText(paragraph)"
              rows="2"
              data-test="docx-paragraph-input"
              @input="
                updateParagraph(paragraph.index, ($event.target as HTMLTextAreaElement).value)
              "
            />
          </div>
          <div class="docx-format-bar">
            <button
              type="button"
              class="docx-fmt"
              :class="{ active: formatOf(paragraph).alignment === 'left' }"
              :title="t('workbench.docx.alignLeft')"
              @click="setFormat(paragraph.index, 'alignment', 'left')"
            >
              ⇤
            </button>
            <button
              type="button"
              class="docx-fmt"
              :class="{ active: formatOf(paragraph).alignment === 'center' }"
              :title="t('workbench.docx.alignCenter')"
              @click="setFormat(paragraph.index, 'alignment', 'center')"
            >
              ↔
            </button>
            <button
              type="button"
              class="docx-fmt"
              :class="{ active: formatOf(paragraph).alignment === 'right' }"
              :title="t('workbench.docx.alignRight')"
              @click="setFormat(paragraph.index, 'alignment', 'right')"
            >
              ⇥
            </button>
            <span class="docx-fmt-sep" />
            <button
              type="button"
              class="docx-fmt bold"
              :class="{ active: formatOf(paragraph).bold }"
              :title="t('workbench.docx.bold')"
              @click="toggleFormat(paragraph, 'bold')"
            >
              B
            </button>
            <button
              type="button"
              class="docx-fmt italic"
              :class="{ active: formatOf(paragraph).italic }"
              :title="t('workbench.docx.italic')"
              @click="toggleFormat(paragraph, 'italic')"
            >
              I
            </button>
            <button
              type="button"
              class="docx-fmt underline"
              :class="{ active: formatOf(paragraph).underline }"
              :title="t('workbench.docx.underline')"
              @click="toggleFormat(paragraph, 'underline')"
            >
              U
            </button>
            <span class="docx-fmt-sep" />
            <label class="docx-fmt-field" :title="t('workbench.docx.color')">
              <input
                type="color"
                :value="formatOf(paragraph).color || '#111827'"
                @change="
                  setFormat(
                    paragraph.index,
                    'color',
                    ($event.target as HTMLInputElement).value.replace('#', '').toUpperCase(),
                  )
                "
              />
            </label>
            <label class="docx-fmt-field" :title="t('workbench.docx.size')">
              <input
                type="number"
                min="8"
                max="72"
                :value="Number(formatOf(paragraph).size || 12)"
                @change="
                  setFormat(
                    paragraph.index,
                    'size',
                    Number(($event.target as HTMLInputElement).value) || 12,
                  )
                "
              />
            </label>
          </div>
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
.docx-block {
  display: flex;
  flex-direction: column;
  gap: 4px;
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
.docx-format-bar {
  display: flex;
  align-items: center;
  gap: 4px;
  padding-left: 2px;
}
.docx-fmt {
  min-width: 24px;
  height: 24px;
  padding: 0 6px;
  border-radius: 6px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 12px;
  cursor: pointer;
}
.docx-fmt.bold {
  font-weight: 700;
}
.docx-fmt.italic {
  font-style: italic;
}
.docx-fmt.underline {
  text-decoration: underline;
}
.docx-fmt.active {
  border-color: var(--aicss-accent, #2d6bff);
  background: var(--aicss-accent-soft, rgba(45, 107, 255, 0.1));
  color: var(--aicss-accent, #2d6bff);
}
.docx-fmt-sep {
  width: 1px;
  height: 18px;
  background: var(--aicss-border, #e5e7eb);
  margin: 0 2px;
}
.docx-fmt-field input[type='color'] {
  width: 28px;
  height: 24px;
  padding: 0;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 6px;
  background: var(--aicss-card, #fff);
  cursor: pointer;
}
.docx-fmt-field input[type='number'] {
  width: 48px;
  height: 24px;
  padding: 0 4px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 6px;
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 12px;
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
