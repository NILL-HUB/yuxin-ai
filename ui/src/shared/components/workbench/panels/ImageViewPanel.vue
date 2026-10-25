<script setup lang="ts">
/**
 * 图片作业面：大图查看（缩放 / 旋转 / 平移）+ 多图浏览 + 一键进编辑器。
 *
 * 载荷：`url` 直用，或 `document_id + knowledge_base_id` 取详情；
 * `items`（[{url,name}]）提供时支持上一张/下一张（同消息多产物场景）。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getErrorMessage } from '@/shared/utils/error'
import { pushWorkbench, type WorkbenchPayload } from '@/shared/views/workbench'
import { resolvePreviewSource, type PreviewSource } from './shared'

const props = defineProps<{ payload: WorkbenchPayload }>()
const { t } = useI18n()

const sources = ref<PreviewSource[]>([])
const index = ref(0)
const loading = ref(false)
const errorText = ref('')
const scale = ref(1)
const rotation = ref(0)
const offsetX = ref(0)
const offsetY = ref(0)
const dragging = ref(false)
let dragOrigin = { x: 0, y: 0, offsetX: 0, offsetY: 0 }

const current = computed<PreviewSource | null>(() => sources.value[index.value] || null)
const viewportRef = ref<HTMLElement | null>(null)
const imageRef = ref<HTMLImageElement | null>(null)

const load = async () => {
  loading.value = true
  errorText.value = ''
  try {
    const items = Array.isArray(props.payload.items) ? props.payload.items : []
    const resolved: PreviewSource[] = []
    if (items.length) {
      for (const item of items) {
        const source = await resolvePreviewSource({
          ...props.payload,
          id: String(item.document_id || props.payload.id || ''),
          document_id: String(item.document_id || props.payload.document_id || ''),
          url: String(item.url || ''),
          name: String(item.name || ''),
          items: undefined,
        })
        if (source) resolved.push(source)
      }
    } else {
      const source = await resolvePreviewSource({ ...props.payload, items: undefined })
      if (source) resolved.push(source)
    }
    sources.value = resolved
    index.value = 0
    reset()
    if (!resolved.length) errorText.value = t('workbench.image.missingSource')
  } catch (error) {
    errorText.value = getErrorMessage(error, t('workbench.image.loadFailed'))
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void load()
  window.addEventListener('keydown', onKeydown)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('pointermove', onPointerMove)
})
watch(() => props.payload, load)

const reset = () => {
  scale.value = 1
  rotation.value = 0
  offsetX.value = 0
  offsetY.value = 0
}

const zoomBy = (factor: number) => {
  const next = scale.value * factor
  scale.value = Math.min(8, Math.max(0.1, Math.round(next * 100) / 100))
}

const rotate = (deg: number) => {
  rotation.value = (rotation.value + deg + 360) % 360
}

const flipHorizontal = ref(false)
const flipVertical = ref(false)

const onWheel = (event: WheelEvent) => {
  event.preventDefault()
  zoomBy(event.deltaY < 0 ? 1.1 : 0.9)
}

const beginPan = (event: PointerEvent) => {
  if (event.button !== 0) return
  dragging.value = true
  dragOrigin = { x: event.clientX, y: event.clientY, offsetX: offsetX.value, offsetY: offsetY.value }
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', endPan, { once: true })
}

const onPointerMove = (event: PointerEvent) => {
  if (!dragging.value) return
  offsetX.value = dragOrigin.offsetX + (event.clientX - dragOrigin.x)
  offsetY.value = dragOrigin.offsetY + (event.clientY - dragOrigin.y)
}

const endPan = () => {
  dragging.value = false
  window.removeEventListener('pointermove', onPointerMove)
}

const onKeydown = (event: KeyboardEvent) => {
  if (event.key === 'ArrowLeft' && sources.value.length > 1) {
    index.value = (index.value - 1 + sources.value.length) % sources.value.length
    reset()
  }
  if (event.key === 'ArrowRight' && sources.value.length > 1) {
    index.value = (index.value + 1) % sources.value.length
    reset()
  }
}

const step = (delta: number) => {
  if (sources.value.length <= 1) return
  index.value = (index.value + delta + sources.value.length) % sources.value.length
  reset()
}

const editImage = () => {
  const target = current.value
  if (!target) return
  // 压栈式进入编辑器：容器头部出现「返回」，可回到查看器
  pushWorkbench({
    type: 'image_edit',
    id: String(props.payload.document_id || props.payload.id || target.url),
    document_id: String(props.payload.document_id || props.payload.id || ''),
    knowledge_base_id: String(props.payload.knowledge_base_id || ''),
    url: target.url,
    name: target.name,
    title: t('workbench.panels.imageEdit'),
  })
}

const imageStyle = computed(() => ({
  transform: `translate(${offsetX.value}px, ${offsetY.value}px) scale(${
    flipHorizontal.value ? -scale.value : scale.value
  }, ${flipVertical.value ? -scale.value : scale.value}) rotate(${rotation.value}deg)`,
  cursor: dragging.value ? 'grabbing' : 'grab',
}))
</script>

<template>
  <div class="iv-panel">
    <div class="iv-toolbar">
      <button type="button" class="iv-btn" :title="t('workbench.image.zoomOut')" @click="zoomBy(0.9)">−</button>
      <span class="iv-scale">{{ Math.round(scale * 100) }}%</span>
      <button type="button" class="iv-btn" :title="t('workbench.image.zoomIn')" @click="zoomBy(1.1)">＋</button>
      <button type="button" class="iv-btn" @click="rotate(-90)">⟲</button>
      <button type="button" class="iv-btn" @click="rotate(90)">⟳</button>
      <button type="button" class="iv-btn" :class="{ active: flipHorizontal }" @click="flipHorizontal = !flipHorizontal">{{ t('workbench.image.flipH') }}</button>
      <button type="button" class="iv-btn" :class="{ active: flipVertical }" @click="flipVertical = !flipVertical">{{ t('workbench.image.flipV') }}</button>
      <button type="button" class="iv-btn" @click="reset">{{ t('workbench.image.reset') }}</button>
      <span class="iv-spacer" />
      <template v-if="sources.length > 1">
        <button type="button" class="iv-btn" @click="step(-1)">‹</button>
        <span class="iv-counter">{{ index + 1 }}/{{ sources.length }}</span>
        <button type="button" class="iv-btn" @click="step(1)">›</button>
      </template>
      <a v-if="current" class="iv-btn" :href="current.url" target="_blank" rel="noopener" download>
        {{ t('workbench.image.download') }}
      </a>
      <button v-if="current" type="button" class="iv-btn iv-btn-primary" @click="editImage">
        {{ t('workbench.image.edit') }}
      </button>
    </div>
    <div ref="viewportRef" class="iv-viewport" @wheel="onWheel" @pointerdown="beginPan">
      <p v-if="loading" class="iv-hint">{{ t('workbench.image.loading') }}</p>
      <p v-else-if="errorText" class="iv-hint iv-hint-error">{{ errorText }}</p>
      <img
        v-else-if="current"
        ref="imageRef"
        :src="current.url"
        :alt="current.name"
        class="iv-image"
        :style="imageStyle"
        draggable="false"
      />
    </div>
    <p v-if="current" class="iv-meta">{{ current.name }}<span v-if="current.extension"> · {{ current.extension.toUpperCase() }}</span></p>
  </div>
</template>

<style scoped>
.iv-panel { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.iv-toolbar { display: flex; align-items: center; gap: 4px; padding: 8px 10px; border-bottom: 1px solid var(--aicss-border, #e5e7eb); flex-wrap: wrap; }
.iv-spacer { flex: 1; }
.iv-btn { padding: 3px 8px; border-radius: 8px; border: 1px solid var(--aicss-border, #e5e7eb); background: var(--aicss-card, #fff); color: var(--aicss-text, #111827); font-size: 12px; cursor: pointer; text-decoration: none; }
.iv-btn:hover { background: var(--aicss-surface-2, #f3f4f6); }
.iv-btn.active { border-color: var(--aicss-accent, #2d6bff); color: var(--aicss-accent, #2d6bff); }
.iv-btn-primary { background: var(--aicss-accent, #2d6bff); border-color: var(--aicss-accent, #2d6bff); color: #fff; }
.iv-scale, .iv-counter { font-size: 11px; font-family: var(--aicss-font-mono, ui-monospace); color: var(--aicss-text-2, #6b7280); min-width: 34px; text-align: center; }
.iv-viewport { flex: 1; min-height: 0; overflow: hidden; display: flex; align-items: center; justify-content: center; background: var(--aicss-surface-2, #f3f4f6); touch-action: none; }
.iv-image { max-width: 100%; max-height: 100%; transition: transform 0.12s ease-out; user-select: none; }
.iv-hint { color: var(--aicss-text-2, #6b7280); font-size: 12.5px; padding: 16px; }
.iv-hint-error { color: var(--aicss-danger, #dc2626); }
.iv-meta { padding: 6px 12px; font-size: 11px; color: var(--aicss-text-3, #9ca3af); border-top: 1px solid var(--aicss-border, #e5e7eb); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
