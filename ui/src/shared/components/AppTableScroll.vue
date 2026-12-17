<script setup lang="ts">
/**
 * 宽表格横向滚动壳：解决「横向滚动条被压在长表格最底部，必须先滚到页面底部才能拖动」。
 *
 * 用法：把任意宽表格（普通 table 的 overflow-x-auto 包装，或 Arco `<a-table :scroll="{ x }">`）
 * 包进本组件即可。组件会自动识别内部真正的横向滚动容器，在其下方追加一条 sticky 横向滚动条，
 * 滚动条吸附在可见视口底部并与内部滚动位置双向同步，滚动到表格任意位置都能直接拖动。
 *
 * 两类滚动容器都能识别：原生 overflow-x 包装与 Arco Table 自带的横向滚动层；
 * 也可通过 `scrollerSelector` 显式指定内部滚动容器。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { findHorizontalScroller } from '@/shared/utils/horizontal-scroll'

const props = withDefaults(defineProps<{ scrollerSelector?: string }>(), {
  scrollerSelector: '',
})

const rootEl = ref<HTMLElement | null>(null)
const barEl = ref<HTMLElement | null>(null)
const scrollerEl = ref<HTMLElement | null>(null)

const hasOverflow = ref(false)
const scrollWidth = ref(0)
const scrollLeft = ref(0)
const clientWidth = ref(0)

const ariaValueNow = computed(() => Math.round(scrollLeft.value))
const ariaValueMax = computed(() => Math.max(0, Math.round(scrollWidth.value - clientWidth.value)))

let resizeObserver: ResizeObserver | null = null
let mutationObserver: MutationObserver | null = null
let rafId = 0

function onScrollerScroll() {
  const scroller = scrollerEl.value
  const bar = barEl.value
  if (!scroller || !bar) return
  scrollLeft.value = scroller.scrollLeft
  if (Math.abs(bar.scrollLeft - scroller.scrollLeft) > 0.5) {
    bar.scrollLeft = scroller.scrollLeft
  }
}

function onBarScroll() {
  const scroller = scrollerEl.value
  const bar = barEl.value
  if (!scroller || !bar) return
  scrollLeft.value = bar.scrollLeft
  if (Math.abs(scroller.scrollLeft - bar.scrollLeft) > 0.5) {
    scroller.scrollLeft = bar.scrollLeft
  }
}

function unbindScroller() {
  const scroller = scrollerEl.value
  if (!scroller) return
  scroller.removeEventListener('scroll', onScrollerScroll)
  scroller.classList.remove('app-table-scroll__native-hidden')
  resizeObserver?.unobserve(scroller)
  scrollerEl.value = null
}

function bindScroller() {
  const root = rootEl.value
  if (!root) return
  const next = findHorizontalScroller(root, props.scrollerSelector || undefined)
  if (next === scrollerEl.value) return
  unbindScroller()
  if (!next) return
  scrollerEl.value = next
  next.addEventListener('scroll', onScrollerScroll, { passive: true })
  // 只对没有纵向滚动的容器隐藏原生滚动条；有纵向滚动时保留原生滚动条以免连带隐藏纵轴
  const style = window.getComputedStyle(next)
  const scrollsVertically =
    (style.overflowY === 'auto' || style.overflowY === 'scroll') &&
    next.scrollHeight > next.clientHeight + 2
  if (!scrollsVertically) {
    next.classList.add('app-table-scroll__native-hidden')
  }
  resizeObserver?.observe(next)
}

function applyMetrics() {
  const scroller = scrollerEl.value
  if (!scroller) {
    hasOverflow.value = false
    return
  }
  scrollWidth.value = scroller.scrollWidth
  clientWidth.value = scroller.clientWidth
  const overflow = scroller.scrollWidth > scroller.clientWidth + 2
  hasOverflow.value = overflow
  if (!overflow) return
  void nextTick(() => {
    const bar = barEl.value
    const currentScroller = scrollerEl.value
    if (!bar || !currentScroller) return
    if (Math.abs(bar.scrollLeft - currentScroller.scrollLeft) > 0.5) {
      bar.scrollLeft = currentScroller.scrollLeft
    }
    scrollLeft.value = currentScroller.scrollLeft
  })
}

function refresh() {
  if (!rootEl.value) return
  if (!scrollerEl.value || !rootEl.value.contains(scrollerEl.value)) {
    bindScroller()
  }
  applyMetrics()
}

function scheduleRefresh() {
  if (rafId) return
  rafId = window.requestAnimationFrame(() => {
    rafId = 0
    refresh()
  })
}

function handleResize() {
  refresh()
}

onMounted(() => {
  bindScroller()
  applyMetrics()
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => refresh())
    if (rootEl.value) resizeObserver.observe(rootEl.value)
  }
  if (typeof MutationObserver !== 'undefined' && rootEl.value) {
    mutationObserver = new MutationObserver((records) => {
      // 忽略横向滚动条自身 DOM 变化，避免自触发循环
      const bar = barEl.value
      const relevant = records.some((record) => {
        const target = record.target as Node | null
        if (bar && target && (target === bar || bar.contains(target))) return false
        return true
      })
      if (relevant) scheduleRefresh()
    })
    mutationObserver.observe(rootEl.value, {
      childList: true,
      subtree: true,
      characterData: true,
    })
  }
  window.addEventListener('resize', handleResize)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', handleResize)
  if (rafId) window.cancelAnimationFrame(rafId)
  mutationObserver?.disconnect()
  resizeObserver?.disconnect()
  unbindScroller()
})
</script>

<template>
  <div ref="rootEl" class="app-table-scroll">
    <slot />
    <div
      v-show="hasOverflow"
      ref="barEl"
      class="app-table-scroll__bar scrollbar-thin"
      role="scrollbar"
      aria-orientation="horizontal"
      :aria-valuemin="0"
      :aria-valuemax="ariaValueMax"
      :aria-valuenow="ariaValueNow"
      @scroll.passive="onBarScroll"
    >
      <div class="app-table-scroll__spacer" :style="{ width: `${scrollWidth}px` }" />
    </div>
  </div>
</template>

<style scoped>
.app-table-scroll {
  position: relative;
  width: 100%;
  min-width: 0;
}

.app-table-scroll__bar {
  position: sticky;
  bottom: 0;
  z-index: 30;
  box-sizing: border-box;
  height: 12px;
  margin-top: 2px;
  overflow-x: auto;
  overflow-y: hidden;
  overscroll-behavior-x: contain;
  border-radius: 999px;
  background: var(--tw-surface);
}

.app-table-scroll__spacer {
  height: 1px;
}

/* Arco Table 自带的横向滚动条压在表底；统一由常驻滚动条接管 */
.app-table-scroll :deep(.arco-scrollbar-track-direction-horizontal),
.app-table-scroll :deep(.arco-scrollbar-thumb-direction-horizontal) {
  display: none;
}
</style>
