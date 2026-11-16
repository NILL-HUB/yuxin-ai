<template>
  <div class="m-shell" :data-nav="nav">
    <main class="m-shell__content">
      <router-view />
    </main>

    <!-- 底部标签（tabs 形态；drawer 形态由左上角 ☰ 唤起抽屉） -->
    <nav
      v-if="nav === 'tabs' && route.path !== '/m/home'"
      class="m-tabbar"
      aria-label="主导航"
    >
      <RouterLink
        v-for="item in navItems"
        :key="item.key"
        :to="item.to"
        class="m-tabbar__item"
        :class="{ 'is-on': isActive(item.to) }"
      >
        <span class="m-tabbar__iconwrap">
          <component :is="item.icon" class="m-tabbar__icon" />
          <span
            v-if="item.key === 'approvals' && badgeCount > 0"
            class="m-navbadge"
            :aria-label="t('mobile.approvals.badgeLabel', { count: badgeCount })"
          >
            {{ badgeCount > 99 ? '99+' : badgeCount }}
          </span>
        </span>
        <span>{{ t(item.label) }}</span>
      </RouterLink>
    </nav>

    <!-- 抽屉（drawer 形态） -->
    <Transition name="m-fade">
      <div v-if="drawerOpen" class="m-drawer">
        <div class="m-drawer__mask" @click="drawerOpen = false" />
        <aside class="m-drawer__panel" role="dialog" aria-label="导航">
          <div class="m-drawer__head">
            <span class="m-drawer__avatar">{{ accountInitial }}</span>
            <div class="m-drawer__who">
              <div class="m-drawer__name">{{ accountStore.account.name || '-' }}</div>
              <div class="m-drawer__sub">{{ t('mobile.shell.drawerHint') }}</div>
            </div>
            <button type="button" class="m-iconbtn" :aria-label="t('mobile.shell.close')" @click="drawerOpen = false">
              <icon-close />
            </button>
          </div>
          <RouterLink
            v-for="item in navItems"
            :key="item.key"
            :to="item.to"
            class="m-drawer__item"
            :class="{ 'is-on': isActive(item.to) }"
            @click="drawerOpen = false"
          >
            <component :is="item.icon" class="m-drawer__icon" />
            <span class="m-drawer__label">{{ t(item.label) }}</span>
            <span
              v-if="item.key === 'approvals' && badgeCount > 0"
              class="m-navbadge m-navbadge--drawer"
              :aria-label="t('mobile.approvals.badgeLabel', { count: badgeCount })"
            >
              {{ badgeCount > 99 ? '99+' : badgeCount }}
            </span>
          </RouterLink>
        </aside>
      </div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端布局壳：两种导航形态共用一个内容区。
 *
 * - `tabs`：底部常驻标签（对话 / 审批 / 设备 / 我的）；
 * - `drawer`：无底栏，子页面顶栏左侧的 ☰ 调用 `useMobileShellContext().openDrawer()`
 *   唤起本壳的抽屉。形态由新手引导首选、可在「我的 → 主题与外观」修改。
 *
 * 业务逻辑（services / models / i18n / 组件基座）与桌面端完全共用。
 */
import { computed, onMounted, onUnmounted, provide, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useAccountStore } from '@/shared/stores/account'
import { MOBILE_SHELL_CONTEXT, useMobileShell } from './use-mobile-shell'
import { useMobileApprovalsLive } from './use-mobile-approvals-live'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const accountStore = useAccountStore()
const { nav, onboarded } = useMobileShell()
const { badgeCount, start: startApprovalsLive, stop: stopApprovalsLive } = useMobileApprovalsLive()

const drawerOpen = ref(false)

provide(MOBILE_SHELL_CONTEXT, { openDrawer: () => (drawerOpen.value = true) })

const navItems = [
  { key: 'chat', label: 'mobile.shell.sessions', to: '/m/chat', icon: 'icon-message' },
  { key: 'approvals', label: 'mobile.shell.approvals', to: '/m/approvals', icon: 'icon-check-circle' },
  { key: 'devices', label: 'mobile.shell.devices', to: '/m/devices', icon: 'icon-computer' },
  { key: 'mine', label: 'mobile.shell.mine', to: '/m/mine', icon: 'icon-user' },
] as const

// 「对话」域含会话列表与消息流，两者同域高亮
const isActive = (to: string) =>
  to === '/m/chat'
    ? route.path.startsWith('/m/chat') || route.path.startsWith('/m/session')
    : route.path.startsWith(to)

const accountInitial = computed(() => (accountStore.account.name || '?').trim().charAt(0))

onMounted(() => {
  startApprovalsLive()
  // 首次进入且未完成引导 → 引导页（引导完成后再回会话列表）
  if (!onboarded.value) {
    void router.replace({ path: '/m/onboarding' })
  }
})

onUnmounted(() => {
  stopApprovalsLive()
})

// 页面切换时收起残留抽屉（drawer 形态）
watch(
  () => route.path,
  () => {
    drawerOpen.value = false
  },
)
</script>

<style scoped>
.m-shell {
  display: flex;
  flex-direction: column;
  height: 100dvh;
  background: var(--aicss-bg);
  color: var(--aicss-text);
}

.m-shell__content {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
}

/* ---------- 底部标签 ---------- */
.m-tabbar {
  display: flex;
  border-top: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  padding-bottom: env(safe-area-inset-bottom, 0);
}
.m-tabbar__item {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
  padding: 8px 0 9px;
  font-size: 11px;
  color: var(--aicss-subtle);
  text-decoration: none;
}
.m-tabbar__item.is-on {
  color: var(--aicss-accent-text);
}
.m-tabbar__icon {
  font-size: 18px;
}
.m-tabbar__iconwrap {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.m-navbadge {
  position: absolute;
  top: -5px;
  left: 11px;
  min-width: 15px;
  height: 15px;
  padding: 0 3px;
  border-radius: 999px;
  background: var(--aicss-accent);
  color: #fff;
  font-size: 9.5px;
  line-height: 15px;
  text-align: center;
  box-shadow: 0 0 0 2px var(--aicss-surface);
}
.m-navbadge--drawer {
  position: static;
  margin-left: auto;
  box-shadow: none;
}
.m-drawer__label { flex: 1; min-width: 0; }

/* ---------- 抽屉 ---------- */
.m-drawer {
  position: fixed;
  inset: 0;
  z-index: 900;
}
.m-drawer__mask {
  position: absolute;
  inset: 0;
  background: rgba(0, 0, 0, 0.45);
}
.m-drawer__panel {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  width: min(82vw, 320px);
  background: var(--aicss-surface);
  border-right: 1px solid var(--aicss-border);
  display: flex;
  flex-direction: column;
  padding: 14px 12px calc(14px + env(safe-area-inset-bottom, 0));
  gap: 6px;
  overflow-y: auto;
}
.m-drawer__head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 4px 12px;
  border-bottom: 1px solid var(--aicss-border);
  margin-bottom: 8px;
}
.m-drawer__avatar {
  width: 36px;
  height: 36px;
  border-radius: 999px;
  background: linear-gradient(135deg, var(--aicss-accent), var(--aicss-violet));
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-weight: 500;
  flex: 0 0 auto;
}
.m-drawer__who { flex: 1; min-width: 0; }
.m-drawer__name { font-weight: 500; }
.m-drawer__sub { font-size: 11.5px; color: var(--aicss-muted); }
.m-drawer__item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 12px;
  border-radius: var(--aicss-radius-sm);
  color: var(--aicss-text-2);
  text-decoration: none;
  font-size: 14px;
}
.m-drawer__item.is-on {
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
}
.m-drawer__icon { font-size: 17px; }

.m-iconbtn {
  appearance: none;
  border: 1px solid transparent;
  background: transparent;
  color: var(--aicss-text-2);
  width: 32px;
  height: 32px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

/* 抽屉动效 */
.m-fade-enter-active,
.m-fade-leave-active {
  transition: opacity 0.18s ease;
}
.m-fade-enter-from,
.m-fade-leave-to {
  opacity: 0;
}
</style>
