<script setup lang="ts">
/**
 * 全局工作台坞（0.2b，2026-10-19）。
 *
 * 为什么上提到布局层：工作台容器原先只挂在 HomeView，文件中心（/files）等
 * 页面即使打开 workbenchState 也**看不见**右侧栏——「从文件中心进预览/编辑」
 * 因此不可达。本组件在 DefaultLayout 渲染，所有页面共享同一作业面。
 *
 * 「让小钰改」跨页：非对话页点击后把指令写入 compose store 并跳转对话页，
 * 由 HomeView 消费预填（不在布局层直接操作输入框）。
 */
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import WorkbenchPanel from '@/components/workbench/WorkbenchPanel.vue'
import {
  openWorkbenchHome,
  reopenWorkbench,
  workbenchState,
} from '@/views/shared/workbench'
import { useWorkbenchComposeStore } from '@/stores/workbench-compose'

const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const composeStore = useWorkbenchComposeStore()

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
</script>

<template>
  <WorkbenchPanel v-if="workbenchState.open" class="workbench-dock" @compose="onCompose" />
  <button v-else type="button" class="workbench-fab" @click="onFab">
    {{ t('workbench.openFab') }}
  </button>
</template>

<style scoped>
/* 宽屏并列（主内容让出 420px，见 DefaultLayout 的 .layout-main）；
   窄屏为覆盖式抽屉（主内容不让位） */
.workbench-dock {
  position: fixed;
  top: 0;
  right: 0;
  bottom: 0;
  width: 420px;
  z-index: 40;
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

@media (max-width: 1279px) {
  .workbench-dock {
    width: min(92vw, 420px);
    box-shadow: -12px 0 32px rgba(15, 23, 42, 0.16);
  }
}
</style>
