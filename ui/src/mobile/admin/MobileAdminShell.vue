<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { getWorkspaceInboxCounts } from '@/shared/services/admin-workspace'
import { useAdminStore } from '@/shared/stores/admin'
import { createAdaptivePolling } from '@/shared/hooks/use-adaptive-polling'

const { t } = useI18n()
const route = useRoute()
const adminStore = useAdminStore()

const adminName = computed(
  () => adminStore.admin.name || adminStore.admin.username || adminStore.admin.email || '-',
)

const badgeCount = ref(0)
// 收件箱角标：30s 起，无变化退到 90s，页面隐藏暂停（基座统一处理）
const badgePoller = createAdaptivePolling({
  run: () => loadBadge(),
  activeMs: 30_000,
  idleMs: 90_000,
  idleAfter: 2,
})

const navItems = [
  { key: 'overview', to: '/admin/m/overview', icon: 'icon-apps', label: 'admin.workspace.mobile.nav.overview' },
  { key: 'inbox', to: '/admin/m/inbox', icon: 'icon-check-circle', label: 'admin.workspace.mobile.nav.inbox' },
  { key: 'chat', to: '/admin/m/chat', icon: 'icon-message', label: 'admin.workspace.mobile.nav.chat' },
  { key: 'schedules', to: '/admin/m/schedules', icon: 'icon-clock-circle', label: 'admin.workspace.mobile.nav.schedules' },
  { key: 'mine', to: '/admin/m/mine', icon: 'icon-user', label: 'admin.workspace.mobile.nav.mine' },
] as const

const isActive = (to: string) => route.path === to || route.path.startsWith(`${to}/`)

const loadBadge = async (): Promise<boolean> => {
  try {
    const data = await getWorkspaceInboxCounts()
    const next = Number(data.total || 0)
    const changed = next !== badgeCount.value
    badgeCount.value = next
    return changed
  } catch {
    // 角标是增强信息，失败静默，不打扰当前操作。
    return false
  }
}

onMounted(() => {
  badgePoller.start()
})

onUnmounted(() => {
  badgePoller.stop()
})
</script>

<template>
  <div class="ma-shell">
    <header class="ma-console-bar">
      <div class="ma-console-brand">
        <span class="ma-console-dot" />
        <span class="ma-console-badge">{{ t('admin.workspace.mobile.consoleBadge') }}</span>
        <span class="ma-console-title">{{ t('admin.workspace.mobile.consoleTitle') }}</span>
      </div>
      <span class="ma-console-user">{{ adminName }}</span>
    </header>
    <main class="ma-content">
      <router-view />
    </main>
    <nav class="ma-tabbar" aria-label="admin workspace">
      <RouterLink
        v-for="item in navItems"
        :key="item.key"
        :to="item.to"
        class="ma-tab"
        :class="{ 'is-on': isActive(item.to) }"
      >
        <span class="ma-tab-icon">
          <component :is="item.icon" />
          <span v-if="item.key === 'inbox' && badgeCount > 0" class="ma-badge">
            {{ badgeCount > 99 ? '99+' : badgeCount }}
          </span>
        </span>
        <span>{{ t(item.label) }}</span>
      </RouterLink>
    </nav>
  </div>
</template>

<style scoped>
.ma-shell {
  display: flex;
  flex-direction: column;
  height: 100dvh;
  background: var(--aicss-bg);
  color: var(--aicss-text);
}

.ma-content {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
}

.ma-console-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 14px;
  background: var(--color-neutral-10);
  color: var(--color-white);
  box-shadow: 0 1px 0 var(--color-border-2);
}

.ma-console-brand {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.ma-console-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--aicss-accent);
  box-shadow: 0 0 0 3px var(--aicss-accent-soft);
  flex: 0 0 6px;
}

.ma-console-badge {
  font-size: 9px;
  letter-spacing: 0.12em;
  font-weight: 700;
  color: var(--aicss-accent);
  white-space: nowrap;
}

.ma-console-title {
  font-size: 11px;
  color: var(--color-white);
  opacity: 0.72;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ma-console-user {
  font-size: 11px;
  color: var(--color-white);
  opacity: 0.72;
  max-width: 36%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ma-tabbar {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  border-top: 1px solid var(--color-border-2);
  background: var(--color-bg-2);
  padding-bottom: env(safe-area-inset-bottom, 0);
}

.ma-tab {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 3px;
  padding: 8px 4px 6px;
  font-size: 11px;
  color: var(--color-text-3);
  text-decoration: none;
}

.ma-tab.is-on {
  color: var(--aicss-accent);
  font-weight: 600;
}

.ma-tab-icon {
  position: relative;
  display: inline-flex;
  font-size: 19px;
}

.ma-badge {
  position: absolute;
  top: -5px;
  right: -10px;
  min-width: 15px;
  height: 15px;
  padding: 0 4px;
  border-radius: 999px;
  background: var(--aicss-danger);
  color: #fff;
  font-size: 9px;
  line-height: 15px;
  text-align: center;
}
</style>
