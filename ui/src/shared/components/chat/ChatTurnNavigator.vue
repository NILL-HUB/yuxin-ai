<script setup lang="ts">
/**
 * 会话轮次导航（ZCode turn navigator 同款）。
 *
 * 交互与动效对齐 ZCode：
 * - 竖排短横线贴在对话区左侧，悬停/聚焦时以指针所在项为中心逐级展开
 *   （2.6 → 1.7 → 1.25 → 1 倍宽，透明度同步收敛），150ms ease-out 过渡；
 * - 悬停时右侧浮出该轮的用户问题（2 行）与助手回答（3 行）预览；
 * - 点击跳到对应轮次的用户消息。
 *
 * 定位：根节点 absolute 铺满父容器高度、贴左侧；窄于 1080px 的对话区由宿主
 * 通过 `visible` 关闭，避免压住正文（组件自身不做宽度探测）。
 */
import { onBeforeUnmount, ref } from 'vue'
import { useI18n } from 'vue-i18n'

export type ChatTurnNavigatorItem = {
  key: string
  previewText: string
  assistantPreview?: string
}

const props = withDefaults(
  defineProps<{
    items: ChatTurnNavigatorItem[]
    /** 当前滚动位置所在的轮次索引，-1 表示未知 */
    activeIndex?: number
    /** 宿主按对话区宽度控制的显隐 */
    visible?: boolean
  }>(),
  { activeIndex: -1, visible: true },
)

const emit = defineEmits<{ (e: 'jump', index: number): void }>()

const { t } = useI18n()

const hoveredIndex = ref<number | null>(null)
let hoverClearTimer: number | null = null

const clearHoverTimer = () => {
  if (hoverClearTimer === null) return
  window.clearTimeout(hoverClearTimer)
  hoverClearTimer = null
}

/** 离开延迟与 ZCode 的 closeDelay 一致，避免鼠标移向浮层时指针点提前回缩 */
const setHoveredIndex = (index: number | null) => {
  if (index !== null) {
    clearHoverTimer()
    hoveredIndex.value = index
    return
  }
  clearHoverTimer()
  hoverClearTimer = window.setTimeout(() => {
    hoverClearTimer = null
    hoveredIndex.value = null
  }, 80)
}

onBeforeUnmount(clearHoverTimer)

type TurnVisualState = {
  colorTone: 'focus' | 'muted'
  opacity: number
  scaleX: number
}

/** 视觉参数照搬 ZCode：悬停项 2.6 倍宽，相邻项逐级收敛 */
const visualStateOf = (index: number): TurnVisualState => {
  const focusIndex = hoveredIndex.value
  if (focusIndex === null) return { colorTone: 'muted', opacity: 0.58, scaleX: 1 }
  const distance = Math.abs(index - focusIndex)
  if (distance === 0) return { colorTone: 'focus', opacity: 1, scaleX: 2.6 }
  if (distance === 1) return { colorTone: 'muted', opacity: 0.86, scaleX: 1.7 }
  if (distance === 2) return { colorTone: 'muted', opacity: 0.72, scaleX: 1.25 }
  return { colorTone: 'muted', opacity: 0.58, scaleX: 1 }
}

const isActive = (index: number) => index === props.activeIndex

const barClassOf = (index: number) => {
  const emphasized =
    hoveredIndex.value === index || (hoveredIndex.value === null && isActive(index))
  return emphasized ? 'bg-text' : 'bg-subtle'
}

const barStyleOf = (index: number) => {
  const visual = visualStateOf(index)
  return {
    // 无悬停时当前轮次更亮；有悬停时全部按与指针的距离收敛（同 ZCode）
    opacity: hoveredIndex.value === null && isActive(index) ? 0.9 : visual.opacity,
    transform: `scaleX(${visual.scaleX})`,
  }
}
</script>

<template>
  <nav
    v-if="visible && items.length > 1"
    class="chat-turn-nav"
    :aria-label="t('home.messages.navigationLabel')"
  >
    <div class="chat-turn-nav__list scrollbar-w-none" @pointerleave="setHoveredIndex(null)">
      <a-tooltip
        v-for="(item, index) in items"
        :key="item.key"
        position="rt"
        :show-arrow="false"
        :mouse-enter-delay="120"
        :mouse-leave-delay="80"
        content-class="chat-turn-nav__tooltip"
      >
        <button
          type="button"
          class="chat-turn-nav__item"
          :aria-current="isActive(index) ? 'location' : undefined"
          :aria-label="t('home.messages.jumpToMessage', { index: index + 1 })"
          @click="emit('jump', index)"
          @pointerenter="setHoveredIndex(index)"
          @focus="setHoveredIndex(index)"
          @blur="setHoveredIndex(null)"
        >
          <span
            class="chat-turn-nav__bar"
            :class="barClassOf(index)"
            :style="barStyleOf(index)"
            aria-hidden="true"
          />
        </button>
        <template #content>
          <p class="chat-turn-nav__question">{{ item.previewText }}</p>
          <p v-if="item.assistantPreview" class="chat-turn-nav__answer">
            {{ item.assistantPreview }}
          </p>
        </template>
      </a-tooltip>
    </div>
  </nav>
</template>

<style scoped>
.chat-turn-nav {
  position: absolute;
  inset-block: 0;
  /* 距内容卡左缘 12px：避开侧栏折叠把手（伸入内容卡约 13px），
     同时落在宿主预留的左侧槽位里，不压正文。 */
  left: 0.75rem;
  z-index: 20;
  width: 1.5rem;
  pointer-events: none;
}

.chat-turn-nav__list {
  position: absolute;
  left: 0.25rem;
  top: 50%;
  width: 1.5rem;
  max-height: calc(100% - 6rem);
  transform: translateY(-50%);
  overflow-y: auto;
  padding: 0.25rem 0;
  pointer-events: auto;
}

.chat-turn-nav__item {
  display: flex;
  width: 1.5rem;
  height: 0.625rem;
  align-items: center;
  justify-content: flex-start;
  border-radius: 0.125rem;
}

.chat-turn-nav__item:focus-visible {
  outline: 2px solid var(--aicss-accent);
  outline-offset: 2px;
}

.chat-turn-nav__bar {
  display: block;
  width: 0.75rem;
  height: 2px;
  border-radius: 9999px;
  transform-origin: left center;
  transition:
    height 0.15s ease-out,
    opacity 0.15s ease-out,
    transform 0.15s ease-out,
    background-color 0.15s ease-out;
}

@media (prefers-reduced-motion: reduce) {
  .chat-turn-nav__bar {
    transition: none;
  }
}

.chat-turn-nav__question {
  display: -webkit-box;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  white-space: pre-line;
  font-size: 0.875rem;
  font-weight: 500;
  line-height: 1.25rem;
  color: var(--aicss-text);
}

.chat-turn-nav__answer {
  display: -webkit-box;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
  white-space: pre-line;
  margin-top: 0.5rem;
  font-size: 0.875rem;
  line-height: 1.25rem;
  color: color-mix(in srgb, var(--aicss-text-2) 80%, transparent);
}

/* 浮层渲染在 body（Arco popup），不能被 scoped 限定 */
:global(.arco-tooltip-content.chat-turn-nav__tooltip) {
  width: 20rem;
  max-width: calc(100vw - 2rem);
  padding: 0.75rem;
  border: 1px solid var(--aicss-border);
  border-radius: 0.75rem;
  background-color: var(--aicss-surface);
  color: var(--aicss-text);
  box-shadow: var(--aicss-shadow-card);
  white-space: normal;
}
</style>
