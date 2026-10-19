<script setup lang="ts">
/**
 * PDF 可视化编辑器——自研扩展包（2026-10-19）。
 *
 * 能力边界（与 2026-10-19 评估一致）：**页级操作 + 叠加文字**——删除 / 上移下移 /
 * 旋转 / 页眉页脚居中叠加文字 / 元数据；**不支持修改正文文字**（需商用栈）。
 * 保存不生成二进制：提交操作序列（delete_page / move_page / rotate_page / add_text /
 * set_metadata），由后端 pypdf + reportlab 按序应用（与「让小钰改」同一版本链）。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

type PdfPage = {
  index: number
  width: number
  height: number
  rotation: number
  text_preview: string
}

const props = defineProps<{
  structure: { pages?: PdfPage[]; page_count?: number; truncated?: boolean }
  url: string
  saving?: boolean
}>()
const emit = defineEmits<{
  (e: 'save', ops: Record<string, unknown>[]): void
  (e: 'cancel'): void
}>()

const { t } = useI18n()

type Position = 'header' | 'footer' | 'center'

const originalPages = computed<PdfPage[]>(() => props.structure.pages || [])
/** 本地页列表（originalIndex + 本地累计旋转，仅用于显示与索引） */
const localPages = ref<Array<{ originalIndex: number; rotation: number }>>([])
const selected = ref(0)
const ops = ref<Record<string, unknown>[]>([])
const textInput = ref('')
const position = ref<Position>('footer')
const textSize = ref(14)

const resetLocal = (pages: PdfPage[]) => {
  localPages.value = pages.map((page) => ({
    originalIndex: page.index,
    rotation: Number(page.rotation) || 0,
  }))
  selected.value = 0
  ops.value = []
}

resetLocal(originalPages.value)

const current = computed(() => localPages.value[selected.value] || null)
const pendingCount = computed(() => ops.value.length)

const previewSrc = computed(() => {
  const url = String(props.url || '').split('#')[0]
  if (!url || !current.value) return ''
  return `${url}#page=${current.value.originalIndex + 1}&zoom=page-fit&toolbar=0&navpanes=0`
})

const selectPage = (index: number) => {
  selected.value = index
}

const deleteCurrent = () => {
  if (!current.value) return
  ops.value = [...ops.value, { op: 'delete_page', page: selected.value }]
  localPages.value = localPages.value.filter((_, index) => index !== selected.value)
  selected.value = Math.max(0, Math.min(selected.value, localPages.value.length - 1))
}

const moveCurrent = (delta: -1 | 1) => {
  const target = selected.value + delta
  if (target < 0 || target >= localPages.value.length) return
  ops.value = [
    ...ops.value,
    { op: 'move_page', from: selected.value, to: target },
  ]
  const next = [...localPages.value]
  const [item] = next.splice(selected.value, 1)
  next.splice(target, 0, item)
  localPages.value = next
  selected.value = target
}

const rotateCurrent = (degrees: 90 | -90) => {
  if (!current.value) return
  ops.value = [
    ...ops.value,
    { op: 'rotate_page', page: selected.value, degrees },
  ]
  localPages.value = localPages.value.map((page, index) =>
    index === selected.value ? { ...page, rotation: page.rotation + degrees } : page,
  )
}

const addText = () => {
  const text = textInput.value.trim()
  if (!text || !current.value) return
  ops.value = [
    ...ops.value,
    {
      op: 'add_text',
      page: selected.value,
      text,
      position: position.value,
      size: textSize.value,
    },
  ]
  textInput.value = ''
}

const reset = () => {
  resetLocal(originalPages.value)
}

const submit = () => {
  if (props.saving) return
  if (!ops.value.length) {
    emit('cancel')
    return
  }
  emit('save', ops.value)
}
</script>

<template>
  <div class="pdf-editor" data-test="pdf-editor">
    <div class="pdf-toolbar">
      <span v-if="pendingCount" class="pdf-pending">
        {{ t('workbench.pdf.pending', { count: pendingCount }) }}
      </span>
      <span class="pdf-spacer" />
      <button type="button" class="pdf-btn" @click="reset">
        {{ t('workbench.pdf.reset') }}
      </button>
      <button
        type="button"
        class="pdf-btn primary"
        :disabled="saving"
        data-test="pdf-save"
        @click="submit"
      >
        {{ saving ? t('workbench.pdf.saving') : t('workbench.pdf.save') }}
      </button>
      <button type="button" class="pdf-btn" :disabled="saving" @click="emit('cancel')">
        {{ t('workbench.pdf.cancel') }}
      </button>
    </div>
    <p v-if="structure.truncated" class="pdf-hint">
      {{ t('workbench.pdf.truncated') }}
    </p>
    <div class="pdf-body">
      <aside class="pdf-pages">
        <button
          v-for="(page, index) in localPages"
          :key="`${page.originalIndex}-${index}`"
          type="button"
          class="pdf-page-item"
          :class="{ active: index === selected }"
          @click="selectPage(index)"
        >
          <span class="pdf-page-no">{{ t('workbench.pdf.page', { n: index + 1 }) }}</span>
          <span v-if="page.rotation" class="pdf-page-rot">
            {{ page.rotation }}°
          </span>
        </button>
        <p v-if="!localPages.length" class="pdf-hint">{{ t('workbench.pdf.empty') }}</p>
      </aside>

      <section class="pdf-main">
        <div class="pdf-actions">
          <button type="button" class="pdf-btn" @click="deleteCurrent">
            {{ t('workbench.pdf.deletePage') }}
          </button>
          <button type="button" class="pdf-btn" @click="moveCurrent(-1)">
            {{ t('workbench.pdf.moveUp') }}
          </button>
          <button type="button" class="pdf-btn" @click="moveCurrent(1)">
            {{ t('workbench.pdf.moveDown') }}
          </button>
          <button type="button" class="pdf-btn" @click="rotateCurrent(-90)">
            {{ t('workbench.pdf.rotateLeft') }}
          </button>
          <button type="button" class="pdf-btn" @click="rotateCurrent(90)">
            {{ t('workbench.pdf.rotateRight') }}
          </button>
        </div>
        <div class="pdf-actions">
          <input
            v-model="textInput"
            type="text"
            class="pdf-text-input"
            :placeholder="t('workbench.pdf.textPlaceholder')"
            data-test="pdf-text-input"
          />
          <select v-model="position" class="pdf-select" data-test="pdf-position">
            <option value="header">{{ t('workbench.pdf.positionHeader') }}</option>
            <option value="center">{{ t('workbench.pdf.positionCenter') }}</option>
            <option value="footer">{{ t('workbench.pdf.positionFooter') }}</option>
          </select>
          <input v-model.number="textSize" type="number" min="8" max="60" class="pdf-size" />
          <button type="button" class="pdf-btn" data-test="pdf-add-text" @click="addText">
            {{ t('workbench.pdf.addText') }}
          </button>
        </div>
        <p class="pdf-hint">{{ t('workbench.pdf.previewHint') }}</p>
        <iframe v-if="previewSrc" :src="previewSrc" class="pdf-preview" title="PDF preview" />
      </section>
    </div>
  </div>
</template>

<style scoped>
.pdf-editor {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}
.pdf-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 2px 8px;
  flex: none;
  flex-wrap: wrap;
}
.pdf-spacer {
  flex: 1;
}
.pdf-pending {
  font-size: 11.5px;
  color: var(--aicss-accent-text, #2d6bff);
}
.pdf-btn {
  padding: 3px 10px;
  border-radius: 8px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 12px;
  cursor: pointer;
}
.pdf-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.pdf-btn.primary {
  border-color: var(--aicss-accent, #2d6bff);
  background: var(--aicss-accent, #2d6bff);
  color: #fff;
}
.pdf-hint {
  margin: 0 0 6px;
  font-size: 12px;
  color: var(--aicss-text-2, #6b7280);
}
.pdf-body {
  flex: 1;
  min-height: 0;
  display: flex;
  gap: 10px;
}
.pdf-pages {
  width: 120px;
  flex: none;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.pdf-page-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 4px;
  padding: 6px 8px;
  border-radius: 8px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  background: var(--aicss-card, #fff);
  font-size: 12px;
  color: var(--aicss-text, #111827);
  cursor: pointer;
  text-align: left;
}
.pdf-page-item.active {
  border-color: var(--aicss-accent, #2d6bff);
  background: var(--aicss-accent-soft, rgba(45, 107, 255, 0.08));
}
.pdf-page-rot {
  font-size: 10.5px;
  color: var(--aicss-text-2, #6b7280);
}
.pdf-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.pdf-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.pdf-text-input {
  flex: 1;
  min-width: 120px;
  padding: 4px 8px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 8px;
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 12px;
}
.pdf-select,
.pdf-size {
  padding: 4px 6px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 8px;
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 12px;
}
.pdf-size {
  width: 64px;
}
.pdf-preview {
  flex: 1;
  min-height: 240px;
  width: 100%;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 8px;
  background: var(--aicss-surface-2, #f3f4f6);
}
</style>
