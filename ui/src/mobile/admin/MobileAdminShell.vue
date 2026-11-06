<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { getWorkspaceInboxCounts } from '@/shared/services/admin-workspace'

const { t } = useI18n()
const route = useRoute()

const badgeCount = ref(0)
let timer: ReturnType<typeof setInterval> | null = null

const navItems = [
  { key: 'overview', to: '/admin/m/overview', icon: 'icon-apps', label: 'admin.workspace.mobile.nav.overview' },
  { key: 'inbox', to: '/admin/m/inbox', icon: 'icon-check-circle', label: 'admin.workspace.mobile.nav.inbox' },
  { key: 'chat', to: '/admin/m/chat', icon: 'icon-message', label: 'admin.workspace.mobile.nav.chat' },
  { key: 'schedules', to: '/admin/m/schedules', icon: 'icon-clock-circle', label: 'admin.workspace.mobile.nav.schedules' },
  { key: 'mine', to: '/admin/m/mine', icon: 'icon-user', label: 'admin.workspace.mobile.nav.mine' },
] as const

const isActive = (to: string) => route.path === to || route.path.startsWith(`${to}/`)

const loadBadge = async () => {
  try {
    const data = await getWorkspaceInboxCounts()
    badgeCount.value = Number(data.total || 0)
  } catch {
    // 角标是增强信息，失败静默，不打扰当前操作。
  }
}

onMounted(() => {
  void loadBadge()
  timer = setInterval(loadBadge, 30000)
})

onUnmounted(() => {
  if (timer) clearInterval(timer)
})
</script>

<template>
  <div class="ma-shell">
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
  color: var(--color-primary-6);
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
  background: var(--color-danger-6);
  color: #fff;
  font-size: 9px;
  line-height: 15px;
  text-align: center;
}
</style>
