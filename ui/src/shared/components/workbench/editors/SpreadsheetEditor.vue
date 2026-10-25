<script setup lang="ts">
/**
 * 表格可视化编辑器（xlsx）——自研扩展包（2026-10-19）。
 *
 * 交互基准：Univer / Excel 的基础编辑——多工作表标签、行列头、单元格选中与编辑、脏值高亮。
 * 实现取舍：**不在前端生成 xlsx**（避免 SheetJS 版本/CVE 与样式丢失），保存时把改动
 * diff 成结构化 ops（set_cell / append_row），由后端 DocumentEditService 应用——
 * 与「让小钰改」同一引擎、同一版本链（双快照 + base_version 乐观锁）。
 */
import { computed, nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'

type SpreadsheetRow = { row: number; values: Array<string | null> }
type SpreadsheetSheet = {
  name: string
  row_count: number
  column_count: number
  rows: SpreadsheetRow[]
}

const props = defineProps<{
  structure: { sheets?: SpreadsheetSheet[]; truncated?: boolean }
  saving?: boolean
}>()
const emit = defineEmits<{
  (e: 'save', ops: Record<string, unknown>[]): void
  (e: 'cancel'): void
}>()

const { t } = useI18n()

const MAX_COLS = 30
const sheets = computed<SpreadsheetSheet[]>(() => props.structure.sheets || [])
const activeIndex = ref(0)
const activeSheet = computed(() => sheets.value[activeIndex.value] || null)
const gridRef = ref<HTMLElement | null>(null)

/** 脏值：key = `${sheetIndex}:${excelRow}:${colIndex}`（excelRow 为 1 起的真实行号） */
const edits = ref<Record<string, string>>({})
/** 追加行：sheetIndex -> 每行的值数组 */
const appended = ref<Record<number, string[][]>>({})
const editing = ref<{ row: number; col: number } | null>(null)
const editingValue = ref('')
const selected = ref<{ row: number; col: number } | null>(null)

const columnCount = computed(() =>
  Math.min(Math.max(activeSheet.value?.column_count || 0, 1), MAX_COLS),
)
const columns = computed(() =>
  Array.from({ length: columnCount.value }, (_, index) => columnLetter(index + 1)),
)

function columnLetter(index: number): string {
  let value = index
  let result = ''
  while (value > 0) {
    const rem = (value - 1) % 26
    result = String.fromCharCode(65 + rem) + result
    value = Math.floor((value - 1) / 26)
  }
  return result
}

const baseRow = (excelRow: number): SpreadsheetRow | undefined =>
  activeSheet.value?.rows.find((item) => item.row === excelRow)

const appendedValues = (excelRow: number): string[] | null => {
  const offset = excelRow - (activeSheet.value?.row_count || 0) - 1
  const rows = appended.value[activeIndex.value] || []
  return rows[offset] || null
}

const cellValue = (excelRow: number, colIndex: number): string => {
  const key = `${activeIndex.value}:${excelRow}:${colIndex}`
  const dirty = edits.value[key]
  if (dirty !== undefined) return dirty
  const extra = appendedValues(excelRow)
  if (extra) return extra[colIndex] ?? ''
  const row = baseRow(excelRow)
  const value = row?.values?.[colIndex]
  return value === null || value === undefined ? '' : String(value)
}

const rowsView = computed(() => {
  const sheet = activeSheet.value
  if (!sheet) return []
  const base = sheet.rows.map((row) => ({
    rowNumber: row.row,
    values: columns.value.map((_, colIndex) => cellValue(row.row, colIndex)),
  }))
  const extraRows = appended.value[activeIndex.value] || []
  const startRow = (sheet.row_count || 0) + 1
  return [
    ...base,
    ...extraRows.map((values, offset) => ({
      rowNumber: startRow + offset,
      values: columns.value.map((_, colIndex) => values[colIndex] ?? ''),
    })),
  ]
})

const dirtyCount = computed(
  () => Object.keys(edits.value).length + (appended.value[activeIndex.value] || []).length,
)

const isDirty = (excelRow: number, colIndex: number): boolean =>
  edits.value[`${activeIndex.value}:${excelRow}:${colIndex}`] !== undefined

const isEditing = (excelRow: number, colIndex: number): boolean =>
  editing.value?.row === excelRow && editing.value?.col === colIndex

const selectCell = (excelRow: number, colIndex: number) => {
  selected.value = { row: excelRow, col: colIndex }
}

const startEdit = async (excelRow: number, colIndex: number) => {
  selectCell(excelRow, colIndex)
  editing.value = { row: excelRow, col: colIndex }
  editingValue.value = cellValue(excelRow, colIndex)
  await nextTick()
  const input = gridRef.value?.querySelector<HTMLInputElement>('input.cell-input')
  input?.focus()
  input?.select()
}

const commitEdit = () => {
  if (!editing.value) return
  const { row, col } = editing.value
  edits.value = {
    ...edits.value,
    [`${activeIndex.value}:${row}:${col}`]: editingValue.value,
  }
  editing.value = null
}

const cancelEdit = () => {
  editing.value = null
}

const addRow = () => {
  const current = appended.value[activeIndex.value] || []
  appended.value = {
    ...appended.value,
    [activeIndex.value]: [
      ...current,
      Array.from({ length: columnCount.value }, () => ''),
    ],
  }
}

const switchSheet = (index: number) => {
  activeIndex.value = index
  editing.value = null
  selected.value = null
}

const buildOps = (): Record<string, unknown>[] => {
  const ops: Record<string, unknown>[] = []
  for (const [key, value] of Object.entries(edits.value)) {
    const [sheetIndexRaw, rowRaw, colRaw] = key.split(':')
    const sheetName = sheets.value[Number(sheetIndexRaw)]?.name || ''
    const cell = `${columnLetter(Number(colRaw) + 1)}${rowRaw}`
    ops.push({ op: 'set_cell', sheet: sheetName, cell, value })
  }
  for (const [sheetIndexRaw, rows] of Object.entries(appended.value)) {
    const sheetName = sheets.value[Number(sheetIndexRaw)]?.name || ''
    for (const values of rows) {
      ops.push({ op: 'append_row', sheet: sheetName, values })
    }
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
  <div class="sheet-editor" data-test="spreadsheet-editor">
    <div class="sheet-toolbar">
      <div class="sheet-tabs">
        <button
          v-for="(sheet, index) in sheets"
          :key="sheet.name"
          type="button"
          class="sheet-tab"
          :class="{ active: index === activeIndex }"
          @click="switchSheet(index)"
        >
          {{ sheet.name }}
        </button>
      </div>
      <span v-if="dirtyCount" class="sheet-dirty">
        {{ t('workbench.spreadsheet.dirty', { count: dirtyCount }) }}
      </span>
      <button type="button" class="sheet-btn" @click="addRow">
        {{ t('workbench.spreadsheet.addRow') }}
      </button>
      <button
        type="button"
        class="sheet-btn primary"
        :disabled="saving"
        data-test="sheet-save"
        @click="submit"
      >
        {{ saving ? t('workbench.spreadsheet.saving') : t('workbench.spreadsheet.save') }}
      </button>
      <button type="button" class="sheet-btn" :disabled="saving" @click="emit('cancel')">
        {{ t('workbench.spreadsheet.cancel') }}
      </button>
    </div>
    <p v-if="structure.truncated" class="sheet-hint">
      {{ t('workbench.spreadsheet.truncated', { rows: 100, cols: 30 }) }}
    </p>
    <div ref="gridRef" class="sheet-grid-wrap">
      <table v-if="rowsView.length" class="sheet-grid">
        <thead>
          <tr>
            <th class="corner"></th>
            <th v-for="column in columns" :key="column">{{ column }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rowsView" :key="row.rowNumber">
            <th class="row-head">{{ row.rowNumber }}</th>
            <td
              v-for="(value, colIndex) in row.values"
              :key="colIndex"
              class="cell"
              :class="{
                dirty: isDirty(row.rowNumber, colIndex),
                selected: selected?.row === row.rowNumber && selected?.col === colIndex,
              }"
              @click="selectCell(row.rowNumber, colIndex)"
              @dblclick="startEdit(row.rowNumber, colIndex)"
            >
              <input
                v-if="isEditing(row.rowNumber, colIndex)"
                v-model="editingValue"
                class="cell-input"
                @blur="commitEdit"
                @keydown.enter.prevent="commitEdit"
                @keydown.esc.prevent="cancelEdit"
              />
              <span v-else>{{ value }}</span>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-else class="sheet-hint">{{ t('workbench.spreadsheet.empty') }}</p>
    </div>
  </div>
</template>

<style scoped>
.sheet-editor {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}
.sheet-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 6px 2px 8px;
  flex: none;
}
.sheet-tabs {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
  min-width: 0;
}
.sheet-tab {
  padding: 3px 10px;
  font-size: 12px;
  border-radius: 8px 8px 0 0;
  border: 1px solid var(--aicss-border, #e5e7eb);
  background: var(--aicss-surface-2, #f3f4f6);
  color: var(--aicss-text-2, #6b7280);
  cursor: pointer;
}
.sheet-tab.active {
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-weight: 600;
}
.sheet-dirty {
  font-size: 11.5px;
  color: var(--aicss-accent-text, #2d6bff);
}
.sheet-btn {
  padding: 3px 10px;
  border-radius: 8px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 12px;
  cursor: pointer;
}
.sheet-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.sheet-btn.primary {
  border-color: var(--aicss-accent, #2d6bff);
  background: var(--aicss-accent, #2d6bff);
  color: #fff;
}
.sheet-hint {
  margin: 0 0 6px;
  font-size: 12px;
  color: var(--aicss-text-2, #6b7280);
}
.sheet-grid-wrap {
  flex: 1;
  min-height: 0;
  overflow: auto;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 8px;
  background: var(--aicss-card, #fff);
}
.sheet-grid {
  border-collapse: separate;
  border-spacing: 0;
  font-size: 12px;
}
.sheet-grid th,
.sheet-grid td {
  border-right: 1px solid var(--aicss-border, #e5e7eb);
  border-bottom: 1px solid var(--aicss-border, #e5e7eb);
  padding: 0;
  min-width: 96px;
  height: 28px;
}
.sheet-grid thead th {
  position: sticky;
  top: 0;
  z-index: 1;
  background: var(--aicss-surface-2, #f3f4f6);
  color: var(--aicss-text-2, #6b7280);
  font-weight: 500;
  text-align: center;
}
.sheet-grid .corner {
  position: sticky;
  left: 0;
  top: 0;
  z-index: 2;
  min-width: 40px;
  background: var(--aicss-surface-2, #f3f4f6);
}
.sheet-grid .row-head {
  position: sticky;
  left: 0;
  z-index: 1;
  min-width: 40px;
  background: var(--aicss-surface-2, #f3f4f6);
  color: var(--aicss-text-2, #6b7280);
  text-align: center;
  font-weight: 500;
}
.cell {
  cursor: cell;
}
.cell > span {
  display: block;
  padding: 4px 6px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cell.selected {
  outline: 2px solid var(--aicss-accent, #2d6bff);
  outline-offset: -2px;
}
.cell.dirty {
  background: var(--aicss-accent-soft, rgba(45, 107, 255, 0.08));
}
.cell-input {
  width: 100%;
  height: 26px;
  padding: 2px 6px;
  border: 1px solid var(--aicss-accent, #2d6bff);
  outline: none;
  font-size: 12px;
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
}
</style>
