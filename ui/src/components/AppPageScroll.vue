<script setup lang="ts">
/**
 * 统一页面滚动壳：用户端页面级滚动的唯一入口。
 *
 * 负责：撑满布局高度、纵向滚动、统一可见细滚动条、可选最大内容宽度与内边距。
 * 页面根节点不再手写 `h-full overflow-y-auto`，也不再用 `scrollbar-w-none`
 * 把滚动条藏起来（隐藏后用户无法判断内容是否还有更多）。
 */
import { computed } from 'vue'

type PageMaxWidth = 'none' | '3xl' | '4xl' | '5xl' | '6xl' | '7xl'
type PagePadding = 'none' | 'sm' | 'md' | 'lg'
type PageGap = 'none' | 'sm' | 'md' | 'lg'
type PageScrollbar = 'thin' | 'auto' | 'hidden'

const MAX_WIDTH_CLASS: Record<Exclude<PageMaxWidth, 'none'>, string> = {
  '3xl': 'max-w-3xl',
  '4xl': 'max-w-4xl',
  '5xl': 'max-w-5xl',
  '6xl': 'max-w-6xl',
  '7xl': 'max-w-7xl',
}

const PADDING_CLASS: Record<PagePadding, string> = {
  none: '',
  sm: 'px-3 py-4',
  md: 'px-4 py-6',
  lg: 'px-6 py-6',
}

const GAP_CLASS: Record<PageGap, string> = {
  none: '',
  sm: 'gap-2',
  md: 'gap-4',
  lg: 'gap-6',
}

const props = withDefaults(
  defineProps<{
    /** 内容最大宽度；none 表示铺满（管理台/画布类页面） */
    maxWidth?: PageMaxWidth
    padding?: PagePadding
    gap?: PageGap
    /** thin=可见细滚动条（默认），hidden 仅用于确实不需要滚动条的容器 */
    scrollbar?: PageScrollbar
    /** 内容是否至少撑满容器高度 */
    fill?: boolean
  }>(),
  {
    maxWidth: 'none',
    padding: 'md',
    gap: 'md',
    scrollbar: 'thin',
    fill: true,
  },
)

const innerClass = computed(() => [
  'app-page-scroll__inner',
  props.maxWidth !== 'none' ? `${MAX_WIDTH_CLASS[props.maxWidth]} mx-auto` : '',
  PADDING_CLASS[props.padding],
  GAP_CLASS[props.gap],
  props.fill ? 'min-h-full' : '',
])
</script>

<template>
  <div class="app-page-scroll" :class="`app-page-scroll--${scrollbar}`">
    <div :class="innerClass">
      <slot />
    </div>
  </div>
</template>

<style scoped>
.app-page-scroll {
  height: 100%;
  min-height: 0;
  width: 100%;
  overflow-y: auto;
  overflow-x: hidden;
  overscroll-behavior: contain;
  box-sizing: border-box;
}

.app-page-scroll__inner {
  display: flex;
  flex-direction: column;
  box-sizing: border-box;
}

/* 可见细滚动条：替代浏览器原生粗滚动条，也替代各页自写的隐藏滚动条 */
.app-page-scroll--thin {
  scrollbar-width: thin;
  scrollbar-color: var(--tw-border-strong) transparent;
  scrollbar-gutter: stable;
}

.app-page-scroll--thin::-webkit-scrollbar {
  width: 8px;
  height: 8px;
}

.app-page-scroll--thin::-webkit-scrollbar-track {
  background: transparent;
}

.app-page-scroll--thin::-webkit-scrollbar-thumb {
  border: 2px solid transparent;
  border-radius: 999px;
  background: var(--tw-border-strong);
  background-clip: content-box;
}

.app-page-scroll--thin::-webkit-scrollbar-thumb:hover {
  background: var(--tw-muted);
  background-clip: content-box;
}

.app-page-scroll--hidden {
  scrollbar-width: none;
}

.app-page-scroll--hidden::-webkit-scrollbar {
  display: none;
}
</style>
