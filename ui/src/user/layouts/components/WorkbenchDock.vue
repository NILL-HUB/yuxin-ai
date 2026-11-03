<script setup lang="ts">
/**
 * 全局工作台坞（0.2b，2026-10-19；2026-10-21 卡片化 + 可调宽度）。
 *
 * - 宽屏：作为工作区内的**右侧卡片**与中间内容并列（外层由左侧栏包裹，参考 ZCode）；
 * - 窄屏（<1280）：覆盖式抽屉（保持既有行为）；
 * - 宽度可拖拽（左缘手柄 / 双击重置 / 键盘左右键），持久化到 localStorage；
 * - 状态按会话作用域隔离（见 views/shared/workbench.ts）。
 *
 * 「让小钰改」跨页：非对话页点击后把指令写入 compose store 并跳转对话页，
 * 由 HomeView 消费预填（不在布局层直接操作输入框）。
 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import WorkbenchPanel from '@/shared/components/workbench/WorkbenchPanel.vue'
import {
  openWorkbenchHome,
  reopenWorkbench,
  workbenchState,
} from '@/shared/views/workbench'
import { useWorkbenchComposeStore } from '@/user/stores/workbench-compose'

const MIN_WIDTH = 320
const MAX_WIDTH = 1200
const WIDTH_STEP = 16
// 默认宽度按 ZCode 的比例跟随视口（1920 宽屏 → 760px）；用户拖拽后以拖拽值为准
const DEFAULT_WIDTH_RATIO = 0.4
const DEFAULT_WIDTH_MIN = 480
const DEFAULT_WIDTH_MAX = 760
const STORAGE_KEY = 'workbench:width:v3'

const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const composeStore = useWorkbenchComposeStore()

const clampWidth = (value: number) =>
  Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, Math.round(value)))

const resolveDefaultWidth = () => {
  if (typeof window === 'undefined') return DEFAULT_WIDTH_MAX
  const ratioWidth = window.innerWidth * DEFAULT_WIDTH_RATIO
  return clampWidth(Math.min(DEFAULT_WIDTH_MAX, Math.max(DEFAULT_WIDTH_MIN, ratioWidth)))
}

const readStoredWidth = (): number | null => {
  if (typeof window === 'undefined') return null
  const raw = Number(window.localStorage.getItem(STORAGE_KEY))
  return Number.isFinite(raw) && raw > 0 ? clampWidth(raw) : null
}

const storedWidth = readStoredWidth()
const width = ref(storedWidth ?? resolveDefaultWidth())
let userAdjustedWidth = storedWidth !== null

const resizing = ref(false)
let startX = 0
let startWidth = 0

watch(width, (value) => {
  if (!userAdjustedWidth || typeof window === 'undefined') return
  window.localStorage.setItem(STORAGE_KEY, String(Math.round(value)))
})

/** 未手动拖拽时，默认宽度随窗口宽度变化（工作台开合/窗口缩放都保持 ZCode 比例） */
const onWindowResize = () => {
  if (userAdjustedWidth) return
  width.value = resolveDefaultWidth()
}

onMounted(() => {
  window.addEventListener('resize', onWindowResize)
})

const onCompose = (text: string) => {
  composeStore.setPending(text)
  if (route.name !== 'pages-home') {
    void router.push({ name: 'pages-home' })
  }
}

/** 常驻浮标：当前作用域有未关闭的作业面则原样恢复，否则打开通用首页（不是草稿列表） */
const onFab = () => {
  if (!reopenWorkbench()) {
    openWorkbenchHome()
  }
}

const isNarrow = () => (typeof window !== 'undefined' ? window.innerWidth < 1280 : false)

const onResizeStart = (event: PointerEvent) => {
  if (isNarrow()) return
  resizing.value = true
  startX = event.clientX
  startWidth = width.value
  window.addEventListener('pointermove', onResizeMove)
  window.addEventListener('pointerup', onResizeEnd, { once: true })
  document.body.style.cursor = 'col-resize'
  document.body.style.userSelect = 'none'
  event.preventDefault()
}

const onResizeMove = (event: PointerEvent) => {
  if (!resizing.value) return
  // 手柄在卡片左缘：向左拖动 = 变宽
  userAdjustedWidth = true
  width.value = clampWidth(startWidth + (startX - event.clientX))
}

const onResizeEnd = () => {
  resizing.value = false
  window.removeEventListener('pointermove', onResizeMove)
  document.body.style.cursor = ''
  document.body.style.userSelect = ''
}

const resetWidth = () => {
  userAdjustedWidth = false
  if (typeof window !== 'undefined') window.localStorage.removeItem(STORAGE_KEY)
  width.value = resolveDefaultWidth()
}

const adjustWidth = (delta: number) => {
  userAdjustedWidth = true
  width.value = clampWidth(width.value + delta)
}

onBeforeUnmount(() => {
  window.removeEventListener('pointermove', onResizeMove)
  window.removeEventListener('resize', onWindowResize)
  document.body.style.cursor = ''
  document.body.style.userSelect = ''
})
</script>

<template>
  <aside
    v-if="workbenchState.open"
    class="workbench-dock"
    :class="{ 'is-resizing': resizing }"
    :style="{ '--workbench-width': `${width}px` }"
  >
    <button
      type="button"
      class="workbench-resize-handle"
      role="separator"
      aria-orientation="vertical"
      :aria-label="t('workbench.resize')"
      :title="t('workbench.resize')"
      :aria-valuenow="width"
      :aria-valuemin="MIN_WIDTH"
      :aria-valuemax="MAX_WIDTH"
      @pointerdown="onResizeStart"
      @dblclick="resetWidth"
      @keydown.left.prevent="adjustWidth(WIDTH_STEP)"
      @keydown.right.prevent="adjustWidth(-WIDTH_STEP)"
    >
      <span class="workbench-resize-grip" aria-hidden="true" />
    </button>
    <WorkbenchPanel @compose="onCompose" />
  </aside>
  <button v-else type="button" class="workbench-fab" @click="onFab">
    {{ t('workbench.openFab') }}
  </button>
</template>

<style scoped>
/* 宽屏：工作区内与中间内容并列的卡片（圆角/边框/阴影与主内容卡一致） */
.workbench-dock {
  position: relative;
  flex: none;
  width: var(--workbench-width, 760px);
  /* 中间列至少保留约 400px（侧栏 264 + 卡片间距 24 + 中间 412） */
  max-width: min(70vw, calc(100vw - 700px));
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: var(--aicss-radius, 12px);
  background: var(--aicss-surface, #fff);
  box-shadow: var(--aicss-shadow-card);
  animation: workbench-card-in 160ms ease-out;
}

@keyframes workbench-card-in {
  from {
    opacity: 0;
    transform: translateX(6px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

/* 左缘拖拽手柄：命中区 10px，悬停/拖拽时显示细握把 */
.workbench-resize-handle {
  position: absolute;
  left: -5px;
  top: 0;
  bottom: 0;
  width: 10px;
  z-index: 5;
  padding: 0;
  border: none;
  background: transparent;
  cursor: col-resize;
  touch-action: none;
}

.workbench-resize-grip {
  position: absolute;
  left: 4px;
  top: 50%;
  width: 2px;
  height: 36px;
  transform: translateY(-50%);
  border-radius: 999px;
  background: transparent;
  transition: background 0.15s ease;
}

.workbench-resize-handle:hover .workbench-resize-grip,
.workbench-resize-handle:focus-visible .workbench-resize-grip,
.workbench-dock.is-resizing .workbench-resize-grip {
  background: var(--aicss-accent, #2d6bff);
}

.workbench-resize-handle:focus-visible {
  outline: none;
}

.workbench-fab {
  position: fixed;
  right: 16px;
  bottom: 112px;
  z-index: 30;
  padding: 8px 14px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 12.5px;
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12);
  cursor: pointer;
}

.workbench-fab:hover {
  background: var(--aicss-surface-2, #f3f4f6);
}

/* 窄屏：覆盖式抽屉（不让位、不可拖拽），沿用既有交互 */
@media (max-width: 1279px) {
  .workbench-dock {
    position: fixed;
    top: 0;
    right: 0;
    bottom: 0;
    width: min(92vw, 420px);
    max-width: none;
    height: auto;
    border: none;
    border-radius: 0;
    box-shadow: -12px 0 32px rgba(15, 23, 42, 0.16);
    z-index: 40;
  }

  .workbench-resize-handle {
    display: none;
  }
}
</style>
