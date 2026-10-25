<script setup lang="ts">
/**
 * PDF 可视化编辑器——自研扩展包（2026-10-19）。
 *
 * 能力：页级操作（删除/重排/旋转）、页眉页脚居中叠加文字、**正文文字视觉替换**
 * （按文本块坐标覆盖）、**高亮批注框选**（canvas 上拖拽）、元数据。
 *
 * 渲染：使用 vendored 的 pdf.js ESM（`public/pdfjs/pdf.min.mjs`，随项目静态资源分发），
 * 不新增 npm 依赖；据此在 canvas 上绘制页面并支持坐标框选。保存只提交结构化 ops，
 * 由后端 pypdf + reportlab 应用（与「让小钰改」同一版本链）。
 *
 * 边界：视觉覆盖式替换不改原内容流（复制/搜索仍可能命中旧文本）；旋转页上暂不支持框选。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getErrorMessage } from '@/shared/utils/error'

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
type LocalHighlight = { page: number; x: number; y: number; width: number; height: number }

const originalPages = computed<PdfPage[]>(() => props.structure.pages || [])
const localPages = ref<Array<{ originalIndex: number; rotation: number }>>([])
const selected = ref(0)
const ops = ref<Record<string, unknown>[]>([])
const textInput = ref('')
const position = ref<Position>('footer')
const textSize = ref(14)
const highlights = ref<LocalHighlight[]>([])
const replaceFind = ref('')
const replaceTo = ref('')

// pdf.js 渲染状态（vendored 静态资源，只声明实际用到的成员）
type PdfPageProxy = {
  rotate: number
  getViewport: (opts: { scale: number }) => { width: number; height: number }
  render: (opts: {
    canvasContext: CanvasRenderingContext2D | null
    viewport: unknown
  }) => { promise: Promise<void> }
}
type PdfDocumentProxy = {
  getPage: (pageNumber: number) => Promise<PdfPageProxy>
}
type PdfJsLib = {
  getDocument: (opts: {
    url: string
    cMapUrl?: string
    cMapPacked?: boolean
    standardFontDataUrl?: string
  }) => { promise: Promise<PdfDocumentProxy> }
}
const pdfjsLib = ref<PdfJsLib | null>(null)
const pdfDoc = ref<PdfDocumentProxy | null>(null)
const pdfLoading = ref(false)
const renderError = ref('')
const canvasRef = ref<HTMLCanvasElement | null>(null)
const wrapRef = ref<HTMLElement | null>(null)
const viewportScale = ref(1)
const pageSizePt = ref({ width: 0, height: 0 })
const currentRotation = ref(0)
const selection = ref<{ x: number; y: number; w: number; h: number } | null>(null)
const dragging = ref(false)
let dragStart: { x: number; y: number } | null = null

const baseUrl = computed(() => import.meta.env.BASE_URL || '/')

const resetLocal = (pages: PdfPage[]) => {
  localPages.value = pages.map((page) => ({
    originalIndex: page.index,
    rotation: Number(page.rotation) || 0,
  }))
  selected.value = 0
  ops.value = []
  highlights.value = []
  selection.value = null
}

resetLocal(originalPages.value)

const current = computed(() => localPages.value[selected.value] || null)
const pendingCount = computed(() => ops.value.length)
const canHighlight = computed(
  () => Boolean(pdfDoc.value) && currentRotation.value % 360 === 0 && !pdfLoading.value,
)

/** 动态加载 vendored pdf.js（ESM，运行时从静态目录取，不进打包图）。
 *  用 .js 扩展名而非 .mjs：nginx mime.types 无 mjs，会以 octet-stream 返回导致 ESM 不执行。 */
const loadPdfJs = async () => {
  if (pdfjsLib.value) return pdfjsLib.value
  const base = baseUrl.value
  const module = await import(/* @vite-ignore */ `${base}pdfjs/pdf.min.js`)
  module.GlobalWorkerOptions.workerSrc = `${base}pdfjs/pdf.worker.min.js`
  pdfjsLib.value = module
  return module
}

const renderCurrent = async () => {
  const doc = pdfDoc.value
  const canvas = canvasRef.value
  const page = current.value
  if (!doc || !canvas || !page) return
  try {
    const pdfPage = await doc.getPage(page.originalIndex + 1)
    currentRotation.value = Number(pdfPage.rotate || 0) % 360
    const baseViewport = pdfPage.getViewport({ scale: 1 })
    const containerWidth = wrapRef.value?.clientWidth || 560
    const scale = Math.min(Math.max(containerWidth / baseViewport.width, 0.4), 1.8)
    viewportScale.value = scale
    pageSizePt.value = { width: baseViewport.width, height: baseViewport.height }
    const dpr = window.devicePixelRatio || 1
    const viewport = pdfPage.getViewport({ scale: scale * dpr })
    canvas.width = Math.floor(viewport.width)
    canvas.height = Math.floor(viewport.height)
    canvas.style.width = `${viewport.width / dpr}px`
    canvas.style.height = `${viewport.height / dpr}px`
    const context = canvas.getContext('2d')
    if (!context) return
    await pdfPage.render({ canvasContext: context, viewport }).promise
    drawOverlays()
  } catch (error) {
    renderError.value = getErrorMessage(error, t('workbench.pdf.previewUnavailable'))
  }
}

const loadDocument = async () => {
  const url = String(props.url || '').split('#')[0]
  if (!url) {
    renderError.value = t('workbench.pdf.previewUnavailable')
    return
  }
  pdfLoading.value = true
  renderError.value = ''
  try {
    const lib = await loadPdfJs()
    pdfDoc.value = await lib.getDocument({
      url,
      cMapUrl: `${baseUrl.value}pdfjs/cmaps/`,
      cMapPacked: true,
      standardFontDataUrl: `${baseUrl.value}pdfjs/standard_fonts/`,
    }).promise
    await renderCurrent()
  } catch (error) {
    renderError.value = getErrorMessage(error, t('workbench.pdf.previewUnavailable'))
  } finally {
    pdfLoading.value = false
  }
}

/** 在 canvas 上叠加：已提交的本地高亮 + 拖动中的选择框 */
const drawOverlays = () => {
  const canvas = canvasRef.value
  const context = canvas?.getContext('2d')
  if (!canvas || !context || !pageSizePt.value.height) return
  const dpr = window.devicePixelRatio || 1
  const scale = viewportScale.value * dpr
  const pageHeight = pageSizePt.value.height
  context.save()
  for (const item of highlights.value) {
    if (item.page !== selected.value) continue
    const px = item.x * scale
    const py = (pageHeight - (item.y + item.height)) * scale
    context.fillStyle = 'rgba(255, 235, 59, 0.35)'
    context.fillRect(px, py, item.width * scale, item.height * scale)
  }
  if (selection.value) {
    const sel = selection.value
    context.fillStyle = 'rgba(45, 107, 255, 0.12)'
    context.fillRect(sel.x * dpr, sel.y * dpr, sel.w * dpr, sel.h * dpr)
    context.strokeStyle = '#2d6bff'
    context.lineWidth = 1.5
    context.strokeRect(sel.x * dpr, sel.y * dpr, sel.w * dpr, sel.h * dpr)
  }
  context.restore()
}

const toCanvasPoint = (event: PointerEvent): { x: number; y: number } | null => {
  const canvas = canvasRef.value
  if (!canvas) return null
  const rect = canvas.getBoundingClientRect()
  return { x: event.clientX - rect.left, y: event.clientY - rect.top }
}

const onPointerDown = (event: PointerEvent) => {
  if (!canHighlight.value) return
  const point = toCanvasPoint(event)
  if (!point) return
  event.preventDefault()
  dragging.value = true
  dragStart = point
  selection.value = { x: point.x, y: point.y, w: 0, h: 0 }
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', onPointerUp, { once: true })
}

const onPointerMove = (event: PointerEvent) => {
  if (!dragging.value || !dragStart) return
  const point = toCanvasPoint(event)
  if (!point) return
  selection.value = {
    x: Math.min(dragStart.x, point.x),
    y: Math.min(dragStart.y, point.y),
    w: Math.abs(point.x - dragStart.x),
    h: Math.abs(point.y - dragStart.y),
  }
  drawOverlays()
}

const onPointerUp = () => {
  window.removeEventListener('pointermove', onPointerMove)
  if (!dragging.value || !selection.value) {
    dragging.value = false
    selection.value = null
    return
  }
  const sel = selection.value
  dragging.value = false
  if (sel.w < 6 || sel.h < 6) {
    selection.value = null
    drawOverlays()
    return
  }
  const scale = viewportScale.value || 1
  const highlight: LocalHighlight = {
    page: selected.value,
    x: sel.x / scale,
    y: pageSizePt.value.height - (sel.y + sel.h) / scale,
    width: sel.w / scale,
    height: sel.h / scale,
  }
  highlights.value = [...highlights.value, highlight]
  ops.value = [...ops.value, { op: 'add_highlight', ...highlight }]
  selection.value = null
  drawOverlays()
}

onMounted(() => {
  void loadDocument()
  window.addEventListener('resize', onWindowResize)
})
onBeforeUnmount(() => {
  window.removeEventListener('resize', onWindowResize)
  window.removeEventListener('pointermove', onPointerMove)
})
watch(() => props.url, () => void loadDocument())
watch(selected, () => void renderCurrent())

const onWindowResize = () => {
  void renderCurrent()
}

const selectPage = (index: number) => {
  selected.value = index
}

const deleteCurrent = () => {
  if (!current.value) return
  if (localPages.value.length <= 1) return
  ops.value = [...ops.value, { op: 'delete_page', page: selected.value }]
  localPages.value = localPages.value.filter((_, index) => index !== selected.value)
  selected.value = Math.max(0, Math.min(selected.value, localPages.value.length - 1))
}

const moveCurrent = (delta: -1 | 1) => {
  const target = selected.value + delta
  if (target < 0 || target >= localPages.value.length) return
  ops.value = [...ops.value, { op: 'move_page', from: selected.value, to: target }]
  const next = [...localPages.value]
  const [item] = next.splice(selected.value, 1)
  next.splice(target, 0, item)
  localPages.value = next
  selected.value = target
}

const rotateCurrent = (degrees: 90 | -90) => {
  if (!current.value) return
  ops.value = [...ops.value, { op: 'rotate_page', page: selected.value, degrees }]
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

const replaceText = () => {
  const find = replaceFind.value.trim()
  if (!find || !current.value) return
  ops.value = [
    ...ops.value,
    { op: 'replace_text', page: selected.value, find, replace: replaceTo.value },
  ]
  replaceFind.value = ''
  replaceTo.value = ''
}

const reset = () => {
  resetLocal(originalPages.value)
  void renderCurrent()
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
    <p v-if="structure.truncated" class="pdf-hint">{{ t('workbench.pdf.truncated') }}</p>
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
          <span v-if="page.rotation" class="pdf-page-rot">{{ page.rotation }}°</span>
        </button>
        <p v-if="!localPages.length" class="pdf-hint">{{ t('workbench.pdf.empty') }}</p>
      </aside>

      <section class="pdf-main">
        <div class="pdf-actions">
          <button
            type="button"
            class="pdf-btn"
            :disabled="localPages.length <= 1"
            @click="deleteCurrent"
          >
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
            v-model="replaceFind"
            type="text"
            class="pdf-text-input"
            :placeholder="t('workbench.pdf.replaceFindPlaceholder')"
            data-test="pdf-replace-find"
          />
          <input
            v-model="replaceTo"
            type="text"
            class="pdf-text-input"
            :placeholder="t('workbench.pdf.replaceWithPlaceholder')"
            data-test="pdf-replace-to"
          />
          <button type="button" class="pdf-btn" data-test="pdf-replace" @click="replaceText">
            {{ t('workbench.pdf.replaceAction') }}
          </button>
        </div>
        <p class="pdf-hint">{{ t('workbench.pdf.replaceHint') }}</p>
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
        <p class="pdf-hint">
          {{ canHighlight ? t('workbench.pdf.highlightHint') : t('workbench.pdf.highlightDisabled') }}
        </p>
        <div ref="wrapRef" class="pdf-canvas-wrap">
          <canvas
            ref="canvasRef"
            class="pdf-canvas"
            :class="{ 'is-hidden': !pdfDoc }"
            data-test="pdf-canvas"
            @pointerdown="onPointerDown"
          />
          <p v-if="pdfLoading" class="pdf-hint">{{ t('workbench.pdf.loading') }}</p>
          <p v-else-if="renderError" class="pdf-hint pdf-hint-error">{{ renderError }}</p>
        </div>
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
.pdf-hint-error {
  color: var(--aicss-danger, #dc2626);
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
  overflow: auto;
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
.pdf-canvas-wrap {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 8px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 8px;
  background: var(--aicss-surface-2, #f3f4f6);
}
.pdf-canvas {
  max-width: 100%;
  background: #fff;
  box-shadow: 0 4px 16px rgba(15, 23, 42, 0.12);
  cursor: crosshair;
  touch-action: none;
}
.pdf-canvas.is-hidden {
  display: none;
}
</style>
