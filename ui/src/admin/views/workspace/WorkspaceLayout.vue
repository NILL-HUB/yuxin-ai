<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'

const { t } = useI18n()
const route = useRoute()

const items = computed(() => [
  { to: '/admin/workspace/overview', label: t('admin.workspace.nav.overview'), exact: true },
  { to: '/admin/workspace/chat', label: t('admin.workspace.nav.chat') },
  { to: '/admin/workspace/agents', label: t('admin.workspace.nav.agents') },
  { to: '/admin/workspace/inbox', label: t('admin.workspace.nav.inbox') },
  { to: '/admin/workspace/schedules', label: t('admin.workspace.nav.schedules') },
  { to: '/admin/workspace/runs', label: t('admin.workspace.nav.runs') },
  { to: '/admin/workspace/capabilities', label: t('admin.workspace.nav.capabilities') },
])

const isActive = (item: { to: string; exact?: boolean }) => {
  if (item.exact) return route.path === item.to
  return route.path === item.to || route.path.startsWith(`${item.to}/`)
}

const isChat = computed(() => route.path.startsWith('/admin/workspace/chat'))
</script>

<template>
  <div class="workspace-shell" :class="{ 'workspace-shell--chat': isChat }">
    <header class="workspace-head">
      <div>
        <h2 class="workspace-title">{{ t('admin.workspace.title') }}</h2>
        <p class="workspace-subtitle">{{ t('admin.workspace.subtitle') }}</p>
      </div>
    </header>
    <nav class="workspace-tabs">
      <router-link
        v-for="item in items"
        :key="item.to"
        :to="item.to"
        class="workspace-tab"
        :class="{ 'workspace-tab--active': isActive(item) }"
      >
        {{ item.label }}
      </router-link>
    </nav>
    <div class="workspace-body">
      <router-view />
    </div>
  </div>
</template>

<style scoped>
.workspace-shell {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
  width: 100%;
}

.workspace-shell--chat {
  min-height: calc(100vh - 210px);
  padding: 18px 24px 24px;
  box-sizing: border-box;
}

.workspace-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
}

.workspace-title {
  margin: 0;
  font-size: 22px;
  font-weight: 700;
  color: var(--color-text-1);
  line-height: 1.3;
}

.workspace-subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--color-text-3);
}

.workspace-tabs {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 4px;
  border: 1px solid var(--color-border-2);
  border-radius: 10px;
  background: var(--color-bg-2);
  overflow-x: auto;
}

.workspace-tab {
  flex: 0 0 auto;
  padding: 6px 12px;
  border-radius: 7px;
  font-size: 13px;
  color: var(--color-text-2);
  text-decoration: none;
  transition: background 0.16s, color 0.16s;
}

.workspace-tab:hover {
  color: var(--color-text-1);
  background: var(--color-fill-2);
}

.workspace-tab--active {
  color: var(--color-text-1);
  background: var(--color-fill-3);
  font-weight: 600;
}

.workspace-body {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
  flex: 1;
}
</style>
