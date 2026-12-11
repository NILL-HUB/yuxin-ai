<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

/**
 * 桌面端窗口标题栏（仅 Electron 渲染）。
 *
 * 2026-12-10 用户口径：顶部不要单独的分块——删掉品牌文字与背景/分隔线，
 * 整条标题栏透明融入页面；右上角窗口按钮改为自绘的独立胶囊按钮
 * （主窗口 frame:false，不再有系统 caption/overlay 按钮，形状完全由这里定制）。
 *
 * 标题栏只作 36px 高的悬浮拖拽层（`--desktop-titlebar-h` 让内容栏从留白下方开始），
 * 承担两件事：拖拽窗口（含双击最大化）与右上角窗口控制。其余区域完全透明，
 * 露出页面自身背景，因此视觉上与下方内容连成一片。
 */
const { t } = useI18n()

type WindowControlsBridge = {
  minimize: () => void
  toggleMaximize: () => void
  close: () => void
  isMaximized: () => Promise<boolean>
  onMaximizedChanged: (cb: (isMaximized: boolean) => void) => () => void
}

const bridge = (window as unknown as { windowControls?: WindowControlsBridge }).windowControls
const isDesktop = computed(() => Boolean(bridge))
const isMaximized = ref(false)

let unsubscribeMaximized: (() => void) | null = null

onMounted(async () => {
  if (!bridge) return
  try {
    isMaximized.value = await bridge.isMaximized()
  } catch {
    // bridge 未就绪时保持默认
  }
  unsubscribeMaximized = bridge.onMaximizedChanged((value) => {
    isMaximized.value = value
  })
})

onUnmounted(() => {
  unsubscribeMaximized?.()
})

const maximizeIcon = computed(() => (isMaximized.value ? 'restore' : 'maximize'))
</script>

<template>
  <!--
    两层结构（必须拆开）：拖拽层与按钮层不能是父子关系。
    `position: fixed` 容器会自建 stacking context，子元素的 z-[100] 出不去，
    会被页面内容（如首页空状态）盖住导致按钮点不到（2026-12-10 实测 hitTest 命中内容层）。
  -->
  <div
    v-if="isDesktop"
    class="desktop-titlebar fixed left-0 right-0 top-0 h-9 select-none app-region-drag"
    :title="t('desktopTitleBar.doubleClickHint')"
    data-desktop-titlebar
    @dblclick="bridge?.toggleMaximize()"
  />
  <!-- 右上角窗口控制：独立 fixed 层，永远浮在页面内容之上。
       右侧留 24px，避开系统窗口圆角（DWM 约 8px），也不至于过度内缩。 -->
  <div
    v-if="isDesktop"
    class="window-controls fixed right-0 top-0 z-[100] flex h-9 items-center gap-1.5 pr-6 app-region-no-drag"
  >
    <button
      type="button"
      class="titlebar-pill"
      :aria-label="t('desktopTitleBar.minimize')"
      @click="bridge?.minimize()"
    >
      <svg viewBox="0 0 10 10" width="11" height="11" aria-hidden="true">
        <path d="M1.5 5h7" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" />
      </svg>
    </button>
    <button
      type="button"
      class="titlebar-pill"
      :aria-label="isMaximized ? t('desktopTitleBar.restore') : t('desktopTitleBar.maximize')"
      @click="bridge?.toggleMaximize()"
    >
      <svg v-if="maximizeIcon === 'maximize'" viewBox="0 0 10 10" width="11" height="11" aria-hidden="true">
        <rect x="1.8" y="1.8" width="6.4" height="6.4" rx="1.2" fill="none" stroke="currentColor" stroke-width="1.3" />
      </svg>
      <svg v-else viewBox="0 0 10 10" width="11" height="11" aria-hidden="true">
        <rect x="3.2" y="3.2" width="5.4" height="5.4" rx="1" fill="none" stroke="currentColor" stroke-width="1.2" />
        <path d="M1.6 6.6V2.6a1 1 0 0 1 1-1h4" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" />
      </svg>
    </button>
    <button
      type="button"
      class="titlebar-pill titlebar-pill--close"
      :aria-label="t('desktopTitleBar.close')"
      @click="bridge?.close()"
    >
      <svg viewBox="0 0 10 10" width="11" height="11" aria-hidden="true">
        <path d="M2 2l6 6M8 2l-6 6" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" />
      </svg>
    </button>
  </div>
</template>

<style scoped>
/* 拖拽区：-webkit-app-region 是窗口拖动关键 */
.app-region-drag {
  -webkit-app-region: drag;
}
.app-region-no-drag,
.app-region-no-drag * {
  -webkit-app-region: no-drag;
}

/* 独立胶囊窗口按钮：常态浅玻璃底（对比度足够在浅粉/深色背景上显形），
   hover 提亮；关闭按钮 hover 走品牌色 */
.titlebar-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 24px;
  border-radius: 9999px;
  border: 1px solid color-mix(in srgb, var(--aicss-border-strong) 60%, transparent);
  background: color-mix(in srgb, var(--aicss-surface-2) 92%, transparent);
  color: var(--aicss-text-2);
  box-shadow: 0 1px 2px color-mix(in srgb, var(--aicss-text) 10%, transparent);
  /* 不能用 backdrop-filter：透明窗口（transparent: true）上该层不参与 GPU 合成，
     屏幕上看不到按钮（CDP 渲染树却存在，2026-12-10 实测）。 */
  transition:
    background-color 0.16s ease,
    color 0.16s ease,
    border-color 0.16s ease,
    transform 0.1s ease;
}
.titlebar-pill:hover {
  background: var(--aicss-surface);
  border-color: var(--aicss-border-strong);
  color: var(--aicss-text);
}
.titlebar-pill:active {
  transform: scale(0.94);
}
.titlebar-pill:focus-visible {
  outline: 2px solid var(--aicss-accent);
  outline-offset: 1px;
}
.titlebar-pill--close:hover {
  background: var(--aicss-accent-soft);
  border-color: var(--aicss-accent);
  color: var(--aicss-accent-text);
}
</style>
