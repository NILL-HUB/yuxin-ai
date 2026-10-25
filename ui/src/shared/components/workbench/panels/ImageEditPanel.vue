<script setup lang="ts">
/**
 * 图片编辑作业面：自研 Canvas 编辑器（裁剪 / 旋转 / 翻转 / 画笔 / 马赛克 / 文字）。
 *
 * 与 AI 改图互补：**手动粗修**（构图裁剪、遮挡、标注）在本编辑器完成（本地、
 * 确定性、零成本）；**生成式改图**（去水印/扩图/改风格）仍走 AI 工具。
 * 保存：下载 PNG + 上传文件中心（`uploadFileCenterFile`，与用户上传同语义）。
 *
 * 实现：base image + ops[]（操作栈）→ 每次重放渲染（撤销=弹栈，内存友好）。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import { getErrorMessage } from '@/shared/utils/error'
import { uploadFileCenterFile } from '@/shared/services/file-center'
import type { WorkbenchPayload } from '@/shared/views/workbench'
import { resolvePreviewSource } from './shared'

const props = defineProps<{ payload: WorkbenchPayload }>()
const { t } = useI18n()

type Point = { x: number; y: number }
type EditOp =
  | { kind: 'rotate'; deg: 90 | -90 }
  | { kind: 'flip'; axis: 'h' | 'v' }
  | { kind: 'crop'; rect: { x: number; y: number; w: number; h: number } }
  | { kind: 'brush'; color: string; width: number; points: Point[] }
  | { kind: 'mosaic'; block: number; points: Point[] }
  | { kind: 'text'; text: string; x: number; y: number; size: number; color: string }

const loading = ref(false)
const errorText = ref('')
const baseImage = ref<HTMLImageElement | null>(null)
const displayCanvasRef = ref<HTMLCanvasElement | null>(null)
const ops = ref<EditOp[]>([])
const redoOps = ref<EditOp[]>([])
const fileName = ref('image')

type Tool = '' | 'brush' | 'mosaic' | 'crop' | 'text'
const tool = ref<Tool>('')
const brushColor = ref('#e11d48')
const brushWidth = ref(8)
const mosaicBlock = ref(16)
const textContent = ref('')
const textSize = ref(48)
const textColor = ref('#ffffff')
const cropRect = ref<{ x: number; y: number; w: number; h: number } | null>(null)
const saving = ref(false)

let drawingPoints: Point[] = []
let dragStart: Point | null = null
let draggingTool: 'draw' | 'crop' | '' = ''

const load = async () => {
  loading.value = true
  errorText.value = ''
  try {
    const source = await resolvePreviewSource({ ...props.payload, items: undefined })
    if (!source) {
      errorText.value = t('workbench.imageEdit.missingSource')
      return
    }
    fileName.value = source.name.replace(/\.[a-z0-9]+$/i, '') || 'image'
    const image = new Image()
    image.crossOrigin = 'anonymous'
    await new Promise<void>((resolve, reject) => {
      image.onload = () => resolve()
      image.onerror = () => reject(new Error(t('workbench.imageEdit.imageLoadFailed')))
      image.src = source.url
    })
    baseImage.value = image
    ops.value = []
    redoOps.value = []
    cropRect.value = null
    render()
  } catch (error) {
    errorText.value = getErrorMessage(error, t('workbench.imageEdit.loadFailed'))
  } finally {
    loading.value = false
  }
}

onMounted(load)
onBeforeUnmount(() => {
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
})

// ── 渲染：base image + ops 重放 ────────────────────────────────────────────

const applyOps = (image: HTMLImageElement, editOps: EditOp[]): HTMLCanvasElement => {
  let canvas = document.createElement('canvas')
  canvas.width = image.naturalWidth
  canvas.height = image.naturalHeight
  canvas.getContext('2d')?.drawImage(image, 0, 0)

  for (const op of editOps) {
    if (op.kind === 'rotate') {
      const rotated = document.createElement('canvas')
      rotated.width = canvas.height
      rotated.height = canvas.width
      const ctx = rotated.getContext('2d')
      if (ctx) {
        ctx.translate(rotated.width / 2, rotated.height / 2)
        ctx.rotate((op.deg * Math.PI) / 180)
        ctx.drawImage(canvas, -canvas.width / 2, -canvas.height / 2)
      }
      canvas = rotated
    } else if (op.kind === 'flip') {
      const flipped = document.createElement('canvas')
      flipped.width = canvas.width
      flipped.height = canvas.height
      const ctx = flipped.getContext('2d')
      if (ctx) {
        ctx.translate(op.axis === 'h' ? canvas.width : 0, op.axis === 'v' ? canvas.height : 0)
        ctx.scale(op.axis === 'h' ? -1 : 1, op.axis === 'v' ? -1 : 1)
        ctx.drawImage(canvas, 0, 0)
      }
      canvas = flipped
    } else if (op.kind === 'crop') {
      const cropped = document.createElement('canvas')
      cropped.width = Math.max(1, Math.round(op.rect.w))
      cropped.height = Math.max(1, Math.round(op.rect.h))
      cropped
        .getContext('2d')
        ?.drawImage(
          canvas,
          Math.round(op.rect.x),
          Math.round(op.rect.y),
          cropped.width,
          cropped.height,
          0,
          0,
          cropped.width,
          cropped.height,
        )
      canvas = cropped
    } else if (op.kind === 'brush') {
      const ctx = canvas.getContext('2d')
      if (ctx) {
        ctx.strokeStyle = op.color
        ctx.lineWidth = op.width
        ctx.lineCap = 'round'
        ctx.lineJoin = 'round'
        ctx.beginPath()
        op.points.forEach((point, index) => {
          if (index === 0) ctx.moveTo(point.x, point.y)
          else ctx.lineTo(point.x, point.y)
        })
        ctx.stroke()
      }
    } else if (op.kind === 'mosaic') {
      const ctx = canvas.getContext('2d')
      if (ctx) {
        for (const point of op.points) {
          const x = Math.max(0, Math.floor(point.x / op.block) * op.block)
          const y = Math.max(0, Math.floor(point.y / op.block) * op.block)
          const size = Math.min(op.block, canvas.width - x, canvas.height - y)
          if (size <= 0) continue
          const data = ctx.getImageData(x, y, size, size)
          let red = 0
          let green = 0
          let blue = 0
          let alpha = 0
          const pixels = data.data.length / 4
          for (let i = 0; i < data.data.length; i += 4) {
            red += data.data[i]
            green += data.data[i + 1]
            blue += data.data[i + 2]
            alpha += data.data[i + 3]
          }
          ctx.fillStyle = `rgba(${Math.round(red / pixels)},${Math.round(green / pixels)},${Math.round(
            blue / pixels,
          )},${alpha / pixels / 255})`
          ctx.fillRect(x, y, size, size)
        }
      }
    } else if (op.kind === 'text') {
      const ctx = canvas.getContext('2d')
      if (ctx) {
        ctx.font = `bold ${op.size}px sans-serif`
        ctx.fillStyle = op.color
        ctx.strokeStyle = 'rgba(0,0,0,0.55)'
        ctx.lineWidth = Math.max(2, op.size / 12)
        ctx.strokeText(op.text, op.x, op.y)
        ctx.fillText(op.text, op.x, op.y)
      }
    }
  }
  return canvas
}

const render = () => {
  const image = baseImage.value
  const display = displayCanvasRef.value
  if (!image || !display) return
  const result = applyOps(image, ops.value)
  display.width = result.width
  display.height = result.height
  const ctx = display.getContext('2d')
  if (!ctx) return
  ctx.drawImage(result, 0, 0)
  if (cropRect.value) {
    ctx.save()
    ctx.fillStyle = 'rgba(0,0,0,0.35)'
    ctx.fillRect(0, 0, display.width, display.height)
    ctx.clearRect(cropRect.value.x, cropRect.value.y, cropRect.value.w, cropRect.value.h)
    ctx.drawImage(
      result,
      cropRect.value.x,
      cropRect.value.y,
      cropRect.value.w,
      cropRect.value.h,
      cropRect.value.x,
      cropRect.value.y,
      cropRect.value.w,
      cropRect.value.h,
    )
    ctx.strokeStyle = '#2d6bff'
    ctx.lineWidth = Math.max(2, display.width / 400)
    ctx.strokeRect(cropRect.value.x, cropRect.value.y, cropRect.value.w, cropRect.value.h)
    ctx.restore()
  }
}

const commit = (op: EditOp) => {
  ops.value.push(op)
  redoOps.value = []
  render()
}

const undo = () => {
  const op = ops.value.pop()
  if (!op) return
  redoOps.value.push(op)
  render()
}

const redo = () => {
  const op = redoOps.value.pop()
  if (!op) return
  ops.value.push(op)
  render()
}

// ── 画布交互 ────────────────────────────────────────────────────────────────

const toCanvasPoint = (event: PointerEvent): Point | null => {
  const canvas = displayCanvasRef.value
  if (!canvas) return null
  const rect = canvas.getBoundingClientRect()
  if (!rect.width || !rect.height) return null
  return {
    x: (event.clientX - rect.left) * (canvas.width / rect.width),
    y: (event.clientY - rect.top) * (canvas.height / rect.height),
  }
}

const onPointerDown = (event: PointerEvent) => {
  if (tool.value === '' ) return
  const point = toCanvasPoint(event)
  if (!point) return
  if (tool.value === 'text') {
    const text = textContent.value.trim()
    if (!text) {
      Message.info(t('workbench.imageEdit.textEmpty'))
      return
    }
    commit({ kind: 'text', text, x: point.x, y: point.y, size: Number(textSize.value) || 48, color: textColor.value })
    return
  }
  event.preventDefault()
  dragStart = point
  if (tool.value === 'crop') {
    draggingTool = 'crop'
    cropRect.value = { x: point.x, y: point.y, w: 0, h: 0 }
  } else {
    draggingTool = 'draw'
    drawingPoints = [point]
  }
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', onPointerUp, { once: true })
}

const onPointerMove = (event: PointerEvent) => {
  const point = toCanvasPoint(event)
  if (!point || !dragStart) return
  if (draggingTool === 'crop') {
    cropRect.value = {
      x: Math.min(dragStart.x, point.x),
      y: Math.min(dragStart.y, point.y),
      w: Math.abs(point.x - dragStart.x),
      h: Math.abs(point.y - dragStart.y),
    }
    render()
    return
  }
  if (draggingTool === 'draw') {
    drawingPoints.push(point)
    const temp: EditOp =
      tool.value === 'mosaic'
        ? { kind: 'mosaic', block: Number(mosaicBlock.value) || 16, points: [...drawingPoints] }
        : { kind: 'brush', color: brushColor.value, width: Number(brushWidth.value) || 8, points: [...drawingPoints] }
    const image = baseImage.value
    const display = displayCanvasRef.value
    if (image && display) {
      const preview = applyOps(image, [...ops.value, temp])
      const ctx = display.getContext('2d')
      if (ctx && preview.width === display.width && preview.height === display.height) {
        ctx.drawImage(preview, 0, 0)
      }
    }
  }
}

const onPointerUp = () => {
  window.removeEventListener('pointermove', onPointerMove)
  if (draggingTool === 'draw' && drawingPoints.length > 0) {
    if (tool.value === 'mosaic') {
      commit({ kind: 'mosaic', block: Number(mosaicBlock.value) || 16, points: [...drawingPoints] })
    } else {
      commit({ kind: 'brush', color: brushColor.value, width: Number(brushWidth.value) || 8, points: [...drawingPoints] })
    }
    drawingPoints = []
  }
  draggingTool = ''
  dragStart = null
}

const applyCrop = () => {
  const rect = cropRect.value
  if (!rect || rect.w < 8 || rect.h < 8) {
    Message.info(t('workbench.imageEdit.cropTooSmall'))
    return
  }
  commit({ kind: 'crop', rect: { ...rect } })
  cropRect.value = null
  tool.value = ''
  render()
}

// ── 保存 ────────────────────────────────────────────────────────────────────

const exportBlob = (): Promise<Blob | null> =>
  new Promise((resolve) => {
    const canvas = displayCanvasRef.value
    if (!canvas) {
      resolve(null)
      return
    }
    canvas.toBlob((blob) => resolve(blob), 'image/png')
  })

const download = async () => {
  const blob = await exportBlob()
  if (!blob) {
    Message.error(t('workbench.imageEdit.exportFailed'))
    return
  }
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${fileName.value}-edited.png`
  anchor.click()
  URL.revokeObjectURL(url)
}

const saveToCenter = async () => {
  if (saving.value) return
  const blob = await exportBlob()
  if (!blob) {
    Message.error(t('workbench.imageEdit.exportFailed'))
    return
  }
  saving.value = true
  try {
    const file = new File([blob], `${fileName.value}-edited.png`, { type: 'image/png' })
    await uploadFileCenterFile(file, null)
    Message.success(t('workbench.imageEdit.savedToCenter'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('workbench.imageEdit.saveFailed')))
  } finally {
    saving.value = false
  }
}

const toolClass = (name: Tool) => ({ active: tool.value === name })
</script>

<template>
  <div class="ie-panel">
    <div class="ie-toolbar">
      <button type="button" class="ie-btn" :class="toolClass('')" @click="tool = ''">{{ t('workbench.imageEdit.toolNone') }}</button>
      <button type="button" class="ie-btn" @click="commit({ kind: 'rotate', deg: -90 })">⟲</button>
      <button type="button" class="ie-btn" @click="commit({ kind: 'rotate', deg: 90 })">⟳</button>
      <button type="button" class="ie-btn" @click="commit({ kind: 'flip', axis: 'h' })">{{ t('workbench.image.flipH') }}</button>
      <button type="button" class="ie-btn" @click="commit({ kind: 'flip', axis: 'v' })">{{ t('workbench.image.flipV') }}</button>
      <button type="button" class="ie-btn" :class="toolClass('crop')" @click="tool = tool === 'crop' ? '' : 'crop'">{{ t('workbench.imageEdit.toolCrop') }}</button>
      <button type="button" class="ie-btn" :class="toolClass('brush')" @click="tool = tool === 'brush' ? '' : 'brush'">{{ t('workbench.imageEdit.toolBrush') }}</button>
      <button type="button" class="ie-btn" :class="toolClass('mosaic')" @click="tool = tool === 'mosaic' ? '' : 'mosaic'">{{ t('workbench.imageEdit.toolMosaic') }}</button>
      <button type="button" class="ie-btn" :class="toolClass('text')" @click="tool = tool === 'text' ? '' : 'text'">{{ t('workbench.imageEdit.toolText') }}</button>
      <span class="ie-spacer" />
      <button type="button" class="ie-btn" :disabled="!ops.length" @click="undo">{{ t('workbench.videoDraft.undo') }}</button>
      <button type="button" class="ie-btn" :disabled="!redoOps.length" @click="redo">{{ t('workbench.imageEdit.redo') }}</button>
    </div>

    <div class="ie-options">
      <template v-if="tool === 'crop'">
        <button type="button" class="ie-btn ie-btn-primary" :disabled="!cropRect" @click="applyCrop">{{ t('workbench.imageEdit.applyCrop') }}</button>
        <button type="button" class="ie-btn" @click="cropRect = null; render()">{{ t('workbench.imageEdit.clearCrop') }}</button>
      </template>
      <template v-if="tool === 'brush'">
        <label class="ie-field">{{ t('workbench.imageEdit.color') }}<input v-model="brushColor" type="color" /></label>
        <label class="ie-field">{{ t('workbench.imageEdit.width') }}<input v-model.number="brushWidth" type="number" min="1" max="80" /></label>
      </template>
      <template v-if="tool === 'mosaic'">
        <label class="ie-field">{{ t('workbench.imageEdit.block') }}<input v-model.number="mosaicBlock" type="number" min="4" max="64" /></label>
      </template>
      <template v-if="tool === 'text'">
        <label class="ie-field ie-field-wide">{{ t('workbench.imageEdit.text') }}<input v-model="textContent" type="text" :placeholder="t('workbench.imageEdit.textPlaceholder')" /></label>
        <label class="ie-field">{{ t('workbench.imageEdit.size') }}<input v-model.number="textSize" type="number" min="12" max="200" /></label>
        <label class="ie-field">{{ t('workbench.imageEdit.color') }}<input v-model="textColor" type="color" /></label>
      </template>
      <template v-if="tool">
        <span class="ie-hint">{{ tool === 'text' ? t('workbench.imageEdit.textHint') : tool === 'crop' ? t('workbench.imageEdit.cropHint') : t('workbench.imageEdit.drawHint') }}</span>
      </template>
    </div>

    <div class="ie-canvas-wrap">
      <p v-if="loading" class="ie-hint">{{ t('workbench.imageEdit.loading') }}</p>
      <p v-else-if="errorText" class="ie-hint ie-hint-error">{{ errorText }}</p>
      <canvas
        v-show="!loading && !errorText"
        ref="displayCanvasRef"
        class="ie-canvas"
        :class="{ 'ie-canvas-tool': tool !== '' }"
        @pointerdown="onPointerDown"
      />
    </div>

    <div class="ie-actions">
      <button type="button" class="ie-btn" @click="download">{{ t('workbench.imageEdit.download') }}</button>
      <button type="button" class="ie-btn ie-btn-primary" :disabled="saving" @click="saveToCenter">
        {{ saving ? t('workbench.imageEdit.saving') : t('workbench.imageEdit.saveToCenter') }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.ie-panel { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.ie-toolbar { display: flex; align-items: center; gap: 4px; padding: 8px 10px; border-bottom: 1px solid var(--aicss-border, #e5e7eb); flex-wrap: wrap; }
.ie-spacer { flex: 1; }
.ie-btn { padding: 3px 8px; border-radius: 8px; border: 1px solid var(--aicss-border, #e5e7eb); background: var(--aicss-card, #fff); color: var(--aicss-text, #111827); font-size: 12px; cursor: pointer; }
.ie-btn:hover { background: var(--aicss-surface-2, #f3f4f6); }
.ie-btn:disabled { opacity: 0.5; cursor: not-allowed; }
.ie-btn.active { border-color: var(--aicss-accent, #2d6bff); color: var(--aicss-accent, #2d6bff); }
.ie-btn-primary { background: var(--aicss-accent, #2d6bff); border-color: var(--aicss-accent, #2d6bff); color: #fff; }
.ie-options { display: flex; align-items: center; gap: 10px; padding: 6px 10px; flex-wrap: wrap; font-size: 12px; }
.ie-field { display: inline-flex; align-items: center; gap: 5px; color: var(--aicss-text-2, #6b7280); }
.ie-field input[type='number'], .ie-field input[type='text'] { width: 64px; padding: 3px 6px; border: 1px solid var(--aicss-border, #e5e7eb); border-radius: 6px; font-size: 12px; }
.ie-field-wide input[type='text'] { width: 160px; }
.ie-canvas-wrap { flex: 1; min-height: 0; overflow: auto; display: flex; align-items: center; justify-content: center; background: var(--aicss-surface-2, #f3f4f6); padding: 8px; }
.ie-canvas { max-width: 100%; max-height: 100%; background: #fff; box-shadow: var(--aicss-shadow-card, 0 6px 20px rgba(15,23,42,.08)); cursor: default; touch-action: none; }
.ie-canvas-tool { cursor: crosshair; }
.ie-hint { color: var(--aicss-text-2, #6b7280); font-size: 12px; }
.ie-hint-error { color: var(--aicss-danger, #dc2626); }
.ie-actions { display: flex; justify-content: flex-end; gap: 8px; padding: 8px 10px; border-top: 1px solid var(--aicss-border, #e5e7eb); }
</style>
