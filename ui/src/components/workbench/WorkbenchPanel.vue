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
} from '@/views/shared/workbench'
import { WORKBENCH_PANELS } from './registry'

const { t } = useI18n()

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
        class="wb-icon-btn"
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
        class="wb-icon-btn"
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
      <component v-if="panelComponent && payload" :is="panelComponent" :payload="payload" />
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
  background: var(--aicss-card, #fff);
  border-left: 1px solid var(--aicss-border, #e5e7eb);
}

/* ── 统一头部：返回 / 标题 / 关闭（所有作业面共用） ─────────────────── */
.wb-header {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 10px;
  height: 48px;
  flex: none;
  border-bottom: 1px solid var(--aicss-border, #e5e7eb);
}

.wb-title {
  flex: 1;
  min-width: 0;
  font-size: 14.5px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--aicss-text, #111827);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wb-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border: none;
  border-radius: 8px;
  color: var(--aicss-text-2, #6b7280);
  background: transparent;
  cursor: pointer;
  flex: none;
  transition:
    background 0.15s ease,
    color 0.15s ease;
}

.wb-icon-btn:hover {
  background: var(--aicss-surface-2, #f3f4f6);
  color: var(--aicss-text, #111827);
}

.wb-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
}

.wb-empty {
  padding: 24px;
  font-size: 13.5px;
  color: var(--aicss-text-2, #6b7280);
  text-align: center;
}
</style>
