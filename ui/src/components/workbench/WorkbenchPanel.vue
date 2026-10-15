<script setup lang="ts">
/**
 * 右侧工作台容器：通用多功能侧边栏，承载「大型可视化作业」。
 *
 * 职责：顶栏（标题 + 关闭）+ 作业面渲染（按 registry 懒加载）。
 * 布局由宿主页面决定（宽屏并列 / 窄屏抽屉）；打开协议见 `views/shared/workbench.ts`。
 */
import { computed, defineAsyncComponent } from 'vue'
import { useI18n } from 'vue-i18n'
import { closeWorkbench, workbenchState, type WorkbenchPayload } from '@/views/shared/workbench'
import { WORKBENCH_PANELS } from './registry'

const { t } = useI18n()

const payload = computed<WorkbenchPayload | null>(() => workbenchState.payload)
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
    <header class="workbench-header">
      <span class="workbench-title" :title="title">{{ title }}</span>
      <button
        type="button"
        class="workbench-close"
        :aria-label="t('workbench.close')"
        :title="t('workbench.close')"
        @click="closeWorkbench"
      >
        <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
          <path
            d="M3.5 3.5 L12.5 12.5 M12.5 3.5 L3.5 12.5"
            stroke="currentColor"
            stroke-width="1.5"
            stroke-linecap="round"
            fill="none"
          />
        </svg>
      </button>
    </header>
    <div class="workbench-body">
      <component v-if="panelComponent && payload" :is="panelComponent" :payload="payload" />
      <p v-else class="workbench-empty">{{ t('workbench.unknownPanel') }}</p>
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

.workbench-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--aicss-border, #e5e7eb);
  flex: none;
}

.workbench-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--aicss-text, #111827);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.workbench-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: 8px;
  color: var(--aicss-text-2, #6b7280);
  background: transparent;
  cursor: pointer;
  flex: none;
}

.workbench-close:hover {
  background: var(--aicss-surface-2, #f3f4f6);
  color: var(--aicss-text, #111827);
}

.workbench-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
}

.workbench-empty {
  padding: 24px;
  font-size: 13px;
  color: var(--aicss-text-2, #6b7280);
  text-align: center;
}
</style>
