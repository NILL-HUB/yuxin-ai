<script setup lang="ts">
/**
 * 右侧工作台容器：通用多功能侧边栏，承载「大型可视化作业」（参考 ZCode 侧栏模型）。
 *
 * 职责：**统一头部**（返回 / 标题 / 关闭——所有作业面共用同一导航规范，面板不再
 * 自画头部）+ 作业面渲染（按 registry 懒加载）。布局由宿主页面决定（宽屏并列 /
 * 窄屏抽屉）；打开与导航协议见 `views/shared/workbench.ts`（导航栈）。
 */
import { computed, defineAsyncComponent } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  canWorkbenchBack,
  closeWorkbench,
  currentWorkbench,
  workbenchBack,
  type WorkbenchPayload,
} from '@/shared/views/workbench'
import { WORKBENCH_PANELS } from './registry'

const { t } = useI18n()

/** 转发作业面的「让小钰改」：由宿主（WorkbenchDock）统一处理——同页填输入框、
 *  跨页经 compose store 跳转交接。此前未转发导致 VideoDraftPanel 的 compose 事件丢失。 */
const emit = defineEmits<{ (e: 'compose', text: string): void }>()

const payload = computed<WorkbenchPayload | null>(() => currentWorkbench())
const canBack = computed(() => canWorkbenchBack())
const panelDef = computed(() =>
  payload.value ? WORKBENCH_PANELS[String(payload.value.type || '')] || null : null,
)
const panelComponent = computed(() =>
  panelDef.value ? defineAsyncComponent(panelDef.value.component) : null,
)
const title = computed(
  () =>
    String(payload.value?.title || '').trim() ||
    (panelDef.value ? t(panelDef.value.titleKey) : t('workbench.title')),
)
</script>

<template>
  <aside class="workbench-panel">
    <header class="wb-header">
      <button
        v-if="canBack"
        type="button"
        class="wb-icon-btn wb-icon-btn--back"
        :aria-label="t('workbench.back')"
        :title="t('workbench.back')"
        @click="workbenchBack"
      >
        <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
          <path
            d="M9.5 3.5 L5 8 L9.5 12.5"
            stroke="currentColor"
            stroke-width="1.6"
            stroke-linecap="round"
            stroke-linejoin="round"
            fill="none"
          />
        </svg>
      </button>
      <span class="wb-title" :title="title">{{ title }}</span>
      <button
        type="button"
        class="wb-icon-btn wb-icon-btn--close"
        :aria-label="t('workbench.close')"
        :title="t('workbench.close')"
        @click="closeWorkbench"
      >
        <svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true">
          <path
            d="M3.5 3.5 L12.5 12.5 M12.5 3.5 L3.5 12.5"
            stroke="currentColor"
            stroke-width="1.6"
            stroke-linecap="round"
            fill="none"
          />
        </svg>
      </button>
    </header>
    <div class="wb-body">
      <component
        v-if="panelComponent && payload"
        :is="panelComponent"
        :payload="payload"
        @compose="(text: string) => emit('compose', text)"
      />
      <p v-else class="wb-empty">{{ t('workbench.unknownPanel') }}</p>
    </div>
  </aside>
</template>

<style scoped>
.workbench-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  /* 外层的卡片（WorkbenchDock）负责边框/圆角/阴影；容器本身透明，避免双边框 */
  background: transparent;
}

/* ── 统一头部：返回 / 标题 / 关闭（所有作业面共用） ─────────────────── */
.wb-header {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  height: 42px;
  flex: none;
  /* 两侧留出返回/关闭按钮位置，保证标题始终相对整个面板水平居中 */
  padding: 0 38px;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
}

.wb-title {
  flex: 0 1 auto;
  min-width: 0;
  max-width: 100%;
  text-align: center;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--aicss-text, #111827);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wb-icon-btn {
  position: absolute;
  top: 50%;
  transform: translateY(-50%);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border: none;
  border-radius: 6px;
  color: var(--aicss-text-2, #6b7280);
  background: transparent;
  cursor: pointer;
  flex: none;
  transition:
    background 0.15s ease,
    color 0.15s ease;
}

.wb-icon-btn--back {
  left: 6px;
}

.wb-icon-btn--close {
  right: 10px;
}

.wb-icon-btn:hover {
  background: rgba(15, 23, 42, 0.06);
  color: var(--aicss-text, #111827);
}

.wb-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
}

.wb-empty {
  padding: 20px;
  font-size: 12.5px;
  color: var(--aicss-text-3, #9ca3af);
  text-align: center;
}
</style>
