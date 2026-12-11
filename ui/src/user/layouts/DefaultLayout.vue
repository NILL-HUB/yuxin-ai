<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { useLogout } from '@/shared/hooks/use-auth'
import LayoutSidebar from './components/LayoutSidebar.vue'
import { getDesktopAppModeBridge, isDesktopAppModeAvailable } from '@/shared/utils/desktop-app-mode'
import WorkbenchDock from './components/WorkbenchDock.vue'
import RecentConversationsGlobalPopover from './components/RecentConversationsGlobalPopover.vue'
import { useGetCurrentUser } from '@/shared/hooks/use-account'
import { getMembershipSummary } from '@/shared/services/billing'
import { type MembershipSummary } from '@/shared/models/billing'
import { useCredentialStore } from '@/shared/stores/credential'
import { useAccountStore } from '@/shared/stores/account'
import {
  switchWorkbenchScope,
  WORKBENCH_GLOBAL_SCOPE,
  WORKBENCH_NEW_CONVERSATION_SCOPE,
} from '@/shared/views/workbench'
import { isCredentialLoggedIn } from '@/shared/utils/auth'
import { redirectToLogin } from '@/shared/utils/login-redirect'
import {
  SIDEBAR_COLLAPSED_WIDTH,
  SIDEBAR_DEFAULT_WIDTH,
  clampSidebarWidth,
  persistSidebarWidth,
  readStoredSidebarWidth,
} from './sidebar-width'

import IconYujianwo from '@/shared/components/icons/IconYujianwo.vue'
import ThemeSwitch from '@/shared/components/ThemeSwitch.vue'
import ClientDownloadButton from '@/shared/components/ClientDownloadButton.vue'
import { syncThemeFromAccount } from '@/shared/theme'
import { clearPrivacyUnlock, setPrivacyEnabled } from '@/shared/stores/privacy'
import { useRoute } from 'vue-router'
import { getUserAvatarUrl } from '@/shared/utils/helper'
import type { RecentConversation } from '@/shared/models/conversation'

const SettingModal = defineAsyncComponent(
  () => import('@/user/layouts/components/SettingModal.vue'),
)

// 1.定义页面所需数据
const settingModalVisible = ref(false)
const settingModalInitialTab = ref<
  | 'profile'
  | 'security'
  | 'bindings'
  | 'devices'
  | 'myDevices'
  | 'language'
  | 'appearance'
  | 'privacy'
>('profile')
const sidebarCollapsed = ref(false)
const popoverVisible = ref(false)
type RecentConversationsPopoverData = {
  conversations: RecentConversation[]
  loading: boolean
}
type RecentConversationsShowDetail = RecentConversationsPopoverData & {
  triggerRect: { top: number; right: number }
}
const popoverData = ref<RecentConversationsPopoverData | null>(null)
const popoverPosition = ref({ top: 0, left: 0 })
const RECENT_CONVERSATIONS_POPOVER_MARGIN = 12
const OAUTH_RESULT_STORAGE_KEY = 'account_oauth_result'
const router = useRouter()
const route = useRoute()
// PC 客户端形态切换（仅 Electron）：完整面板 → 组件；Web 构建不显示该入口
const desktopAppModeBridge = getDesktopAppModeBridge()
const desktopAppModeAvailable = isDesktopAppModeAvailable()
const switchToWidget = () => {
  void desktopAppModeBridge?.switchAppMode?.('widget')
}

/**
 * 工作台作用域 = 当前上下文：
 * - 对话页按 conversation_id 隔离（新会话未落库时用临时作用域，创建后迁移）；
 * - 其余页面用全局作用域，工作台只承载当前页面打开的作业。
 * 各作用域独立保存 open/stack，切回旧会话时恢复，绝不会把别的会话的草稿带过来。
 */
watch(
  () => [route.name, route.query.conversation_id] as const,
  () => {
    if (route.name === 'pages-home') {
      const conversationId = String(route.query.conversation_id || '').trim()
      switchWorkbenchScope(conversationId || WORKBENCH_NEW_CONVERSATION_SCOPE)
      return
    }
    switchWorkbenchScope(WORKBENCH_GLOBAL_SCOPE)
  },
  { immediate: true },
)
const credentialStore = useCredentialStore()
const accountStore = useAccountStore()
const { handleLogout: handleLogoutHook } = useLogout()
const { current_user, loadCurrentUser } = useGetCurrentUser()
const { t } = useI18n()
const isLoggedIn = computed(() => isCredentialLoggedIn(credentialStore.credential))
const membershipSummary = ref<MembershipSummary | null>(null)
const isMember = computed(() => membershipSummary.value?.membership?.status === 'active')

// tier：'basic' 试用/普通会员（徽章盾图标），'advanced' 付费进阶会员（宝石图标）
const memberLevel = computed<{ label: string; tier: 'basic' | 'advanced' } | null>(() => {
  const membership = membershipSummary.value?.membership
  const plan = membership?.plan
  if (!plan?.code) return null
  // 会员自然到期：身份**回退为免费用户**（2026-10-07 产品要求——不是「已过期」
  // 标识，而是直接回退到免费用户身份；分销资格由服务端联动收紧，已绑定的下级保留）。
  if (membership && (membership.is_active === false || membership.status === 'expired')) {
    return { label: t('layout.account.memberLevel.free'), tier: 'basic' }
  }
  const code = plan.code.toUpperCase()
  if (/^(FREE|TRIAL|TRY|EXPERIENCE)/.test(code)) {
    return { label: t('layout.account.memberLevel.trial'), tier: 'basic' }
  }
  if (code.includes('PRO')) {
    return { label: t('layout.account.memberLevel.pro'), tier: 'advanced' }
  }
  if (/^(VIP|ADV|ELITE|ULTRA|PREMIUM|SUPER|GOLD)/.test(code)) {
    return { label: t('layout.account.memberLevel.advanced'), tier: 'advanced' }
  }
  return { label: t('layout.account.memberLevel.member'), tier: 'basic' }
})
const creditBalance = computed(() => membershipSummary.value?.credit_account?.balance ?? 0)
const formatCredit = (value: number) => Number(value || 0).toLocaleString()

const loadMembershipBadge = async () => {
  try {
    membershipSummary.value = await getMembershipSummary()
  } catch {
    membershipSummary.value = null
  }
}
const getSidebarStorage = (): Storage | null => {
  if (typeof window === 'undefined') return null
  try {
    return window.localStorage
  } catch {
    return null
  }
}
const sidebarExpandedWidth = ref(readStoredSidebarWidth(getSidebarStorage()))
const isSidebarResizing = ref(false)
const sidebarWidth = computed(() =>
  sidebarCollapsed.value ? SIDEBAR_COLLAPSED_WIDTH : sidebarExpandedWidth.value,
)
const MOBILE_BREAKPOINT = 768
const isMobileViewport = ref(false)

const applyViewportMode = () => {
  if (typeof window === 'undefined') return
  const mobile = window.innerWidth <= MOBILE_BREAKPOINT
  isMobileViewport.value = mobile
  if (mobile && !sidebarCollapsed.value) {
    sidebarCollapsed.value = true
  }
}

// ---- 内容切换衔接（淡出 → 换布局 → 淡入） ---------------------------------
// 宽度动画期间直接切换 v-if，文字/列表会瞬间跳变。这里先淡出内容，到中点
// 再替换 collapsed 渲染态，最后淡入；总时长与 260ms 宽度动画对齐。
const SIDEBAR_CONTENT_FADE_MS = 120
const collapsedForContent = ref(sidebarCollapsed.value)
const isSidebarContentHidden = ref(false)
let sidebarContentTimer: ReturnType<typeof setTimeout> | null = null

const clearSidebarContentTimer = () => {
  if (sidebarContentTimer === null) return
  clearTimeout(sidebarContentTimer)
  sidebarContentTimer = null
}

const switchSidebarContentImmediately = (collapsed: boolean) => {
  clearSidebarContentTimer()
  isSidebarContentHidden.value = false
  collapsedForContent.value = collapsed
}

watch(sidebarCollapsed, (collapsed) => {
  // 移动端是抽屉位移（无宽度动画），不做内容淡入淡出
  if (isMobileViewport.value) {
    switchSidebarContentImmediately(collapsed)
    return
  }
  const reduceMotion =
    typeof window !== 'undefined' &&
    window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  if (reduceMotion) {
    switchSidebarContentImmediately(collapsed)
    return
  }
  clearSidebarContentTimer()
  isSidebarContentHidden.value = true
  sidebarContentTimer = setTimeout(() => {
    sidebarContentTimer = null
    collapsedForContent.value = collapsed
    // 等一帧让新布局先以透明状态完成绘制，再触发淡入，避免直接显现造成跳变
    window.requestAnimationFrame(() => {
      isSidebarContentHidden.value = false
    })
  }, SIDEBAR_CONTENT_FADE_MS)
})

// ---- 侧栏宽度拖动（仅展开态、桌面端） -------------------------------------
// 拖动只改展开态宽度；收起态固定 80px。宽度持久化，刷新/重启后保持。
let sidebarResizeState: { startX: number; startWidth: number } | null = null

const onSidebarResizeMove = (event: PointerEvent) => {
  if (!sidebarResizeState) return
  const delta = event.clientX - sidebarResizeState.startX
  sidebarExpandedWidth.value = clampSidebarWidth(sidebarResizeState.startWidth + delta)
}

const stopSidebarResize = () => {
  if (!sidebarResizeState) return
  sidebarResizeState = null
  isSidebarResizing.value = false
  window.removeEventListener('pointermove', onSidebarResizeMove)
  window.removeEventListener('pointerup', stopSidebarResize)
  window.removeEventListener('pointercancel', stopSidebarResize)
  document.body.classList.remove('sidebar-resizing')
  persistSidebarWidth(sidebarExpandedWidth.value, getSidebarStorage())
}

const startSidebarResize = (event: PointerEvent) => {
  if (sidebarCollapsed.value || isMobileViewport.value) return
  if (event.button !== 0) return
  // 不调用 preventDefault：它会让浏览器不再派发后续 click/dblclick，
  // 「双击恢复默认宽度」会失效；拖拽期的文本选中已由 body 的 user-select 关闭。
  sidebarResizeState = {
    startX: event.clientX,
    startWidth: sidebarExpandedWidth.value,
  }
  isSidebarResizing.value = true
  // 捕获指针：拖到窗口外再松手也能收到 pointerup，不会卡在「一直调宽」状态
  try {
    ;(event.currentTarget as HTMLElement | null)?.setPointerCapture?.(event.pointerId)
  } catch {
    // 指针已失效（极少数浏览器时序）时忽略，窗口级监听仍可兜底
  }
  window.addEventListener('pointermove', onSidebarResizeMove)
  window.addEventListener('pointerup', stopSidebarResize)
  window.addEventListener('pointercancel', stopSidebarResize)
  document.body.classList.add('sidebar-resizing')
}

const nudgeSidebarWidth = (delta: number) => {
  if (sidebarCollapsed.value) return
  sidebarExpandedWidth.value = clampSidebarWidth(sidebarExpandedWidth.value + delta)
  persistSidebarWidth(sidebarExpandedWidth.value, getSidebarStorage())
}

const resetSidebarWidth = () => {
  if (sidebarCollapsed.value) return
  sidebarExpandedWidth.value = SIDEBAR_DEFAULT_WIDTH
  persistSidebarWidth(SIDEBAR_DEFAULT_WIDTH, getSidebarStorage())
}

const goHomeAndOpenLogin = () => {
  redirectToLogin()
}

// 2.退出登录按钮
const handleLogout = async () => {
  // 2.1 发起请求退出登录
  await handleLogoutHook()

  // 2.2 清空授权凭证+账号信息
  credentialStore.clear()
  accountStore.clear()

  // 2.3 跳转统一登录页
  await router.replace({ path: '/auth/login' })
}

// 3.登录后拉取当前账号信息
watch(
  isLoggedIn,
  async (loggedIn) => {
    if (!loggedIn) {
      accountStore.clear()
      membershipSummary.value = null
      setPrivacyEnabled(false)
      clearPrivacyUnlock()
      return
    }
    await loadCurrentUser()
    accountStore.update(current_user.value)
    // 主题随账号跨设备：服务端有值以服务端为准；无值把本地选择上行
    syncThemeFromAccount(current_user.value.theme)
    setPrivacyEnabled(Boolean(current_user.value.privacy_enabled))
    loadMembershipBadge()
  },
  { immediate: true },
)

const clamp = (value: number, min: number, max: number) => {
  if (max < min) return min
  return Math.min(Math.max(value, min), max)
}

const adjustRecentConversationsPopoverPosition = async () => {
  if (typeof window === 'undefined' || !popoverVisible.value) return

  await nextTick()

  const popoverElement = document.getElementById('recent-conversations-popover')
  if (!popoverElement) return

  const { innerWidth, innerHeight } = window
  const { width, height } = popoverElement.getBoundingClientRect()

  popoverPosition.value = {
    top: clamp(
      popoverPosition.value.top,
      RECENT_CONVERSATIONS_POPOVER_MARGIN,
      innerHeight - height - RECENT_CONVERSATIONS_POPOVER_MARGIN,
    ),
    left: clamp(
      popoverPosition.value.left,
      RECENT_CONVERSATIONS_POPOVER_MARGIN,
      innerWidth - width - RECENT_CONVERSATIONS_POPOVER_MARGIN,
    ),
  }
}

const handleRecentConversationsShow = (event: Event) => {
  const customEvent = event as CustomEvent<RecentConversationsShowDetail>
  const detail = customEvent.detail
  const rect = detail.triggerRect

  popoverPosition.value = {
    top: rect.top,
    left: rect.right + RECENT_CONVERSATIONS_POPOVER_MARGIN,
  }

  popoverData.value = {
    conversations: detail.conversations,
    loading: detail.loading,
  }
  popoverVisible.value = true

  void adjustRecentConversationsPopoverPosition()
}

const handleRecentConversationsHide = () => {
  popoverVisible.value = false
}

const handleViewportResize = () => {
  void adjustRecentConversationsPopoverPosition()
  applyViewportMode()
}

const clearAccountSettingsQuery = async () => {
  if (route.query.settings !== 'account') return

  const nextQuery = { ...route.query }
  delete nextQuery.settings
  delete nextQuery.tab
  delete nextQuery.t

  await router.replace({
    path: route.path,
    query: nextQuery,
  })
}

const openSettingsFromRoute = () => {
  if (route.query.settings !== 'account') return

  const tab = String(route.query.tab || 'profile')
  if (
    tab === 'security' ||
    tab === 'bindings' ||
    tab === 'devices' ||
    tab === 'myDevices' ||
    tab === 'language' ||
    tab === 'appearance' ||
    tab === 'privacy'
  ) {
    settingModalInitialTab.value = tab
  } else {
    settingModalInitialTab.value = 'profile'
  }
  settingModalVisible.value = true

  const oauthResultRaw = sessionStorage.getItem(OAUTH_RESULT_STORAGE_KEY)
  if (!oauthResultRaw) return

  try {
    const oauthResult = JSON.parse(oauthResultRaw)
    const providerLabel = String(oauthResult.provider || '').toLowerCase()
    const displayName =
      providerLabel === 'github'
        ? 'GitHub'
        : providerLabel === 'google'
          ? 'Google'
          : oauthResult.provider
    if (oauthResult.action === 'bind') {
      Message.success(t('layout.account.oauthBindSuccess', { provider: displayName }))
    }
  } catch {
    Message.success(t('layout.account.oauthBindSuccessFallback'))
  } finally {
    sessionStorage.removeItem(OAUTH_RESULT_STORAGE_KEY)
  }
}

onMounted(() => {
  if (typeof window === 'undefined') return
  applyViewportMode()
  window.addEventListener('recent-conversations:show', handleRecentConversationsShow)
  window.addEventListener('recent-conversations:hide', handleRecentConversationsHide)
  window.addEventListener('resize', handleViewportResize)
  openSettingsFromRoute()
})

onUnmounted(() => {
  if (typeof window === 'undefined') return
  clearSidebarContentTimer()
  stopSidebarResize()
  window.removeEventListener('recent-conversations:show', handleRecentConversationsShow)
  window.removeEventListener('recent-conversations:hide', handleRecentConversationsHide)
  window.removeEventListener('resize', handleViewportResize)
})

watch(
  () => [route.query.settings, route.query.tab, route.query.t],
  () => {
    openSettingsFromRoute()
  },
)

watch(settingModalVisible, async (visible) => {
  if (visible) return
  await clearAccountSettingsQuery()
})
</script>

<template>
  <div
    class="h-full w-full overflow-hidden flex"
    :class="{ 'is-sidebar-resizing': isSidebarResizing }"
    :style="{
      paddingTop: 'var(--desktop-titlebar-h, 0px)',
      boxSizing: 'border-box',
      '--sidebar-edge': `${sidebarWidth - 8}px`,
    }"
  >
    <!-- 侧边栏 - 固定定位，不随右侧滚动 -->
    <a-layout-sider
      class="bg-surface shrink-0 overflow-hidden sidebar-sider"
      :class="{ 'sidebar-sider--mobile': isMobileViewport }"
      :style="{
        width: `${sidebarWidth - 16}px`,
        position: 'fixed',
        left: '8px',
        // 菜单栏顶格（只留卡片自身 8px 边距），不随内容区的顶部留白下移
        top: '8px',
        bottom: '8px',
        height: 'auto',
        transform: isMobileViewport && sidebarCollapsed ? 'translateX(calc(-100% - 16px))' : 'translateX(0)',
        zIndex: isMobileViewport ? (sidebarCollapsed ? 5 : 40) : 10,
      }"
    >
      <div
        class="sidebar-content-fade flex flex-col min-h-0 overflow-hidden px-3 py-2"
        :class="{ 'is-content-hidden': isSidebarContentHidden }"
        style="height: 100%"
      >
        <!-- 顶部 Logo 区 -->
        <div class="shrink-0 flex items-center justify-center">
          <!-- 展开态：Logo + 主题切换（横向） -->
          <div
            v-if="!collapsedForContent"
            class="h-10 flex items-center justify-between w-full gap-1.5 pb-0"
          >
            <div class="flex items-center justify-start flex-1 min-w-0 overflow-hidden pl-1">
              <!-- size 是篆印图标边长，品牌名文本按比例跟随（矢量印，不再是位图 logo） -->
              <IconYujianwo type="character" :size="28" class="shrink-0" />
            </div>
            <ThemeSwitch class="!h-7 !w-7 !text-[13px]" />
          </div>
          <!-- 收起态：Logo + 主题切换（垂直线性、居中） -->
          <div v-else class="flex flex-col items-center justify-center gap-2 py-1">
            <div class="flex items-center justify-center w-10 h-10 shrink-0">
              <IconYujianwo type="full" :size="32" class="shrink-0" />
            </div>
            <ThemeSwitch class="!h-7 !w-7 !text-[13px]" />
          </div>
        </div>
        <!-- 顶部间距 -->
        <div class="mb-3 shrink-0"></div>
        <!-- 侧边栏导航 - 中间可滚动区域 -->
        <layout-sidebar class="flex-1 min-h-0 overflow-hidden" :collapsed="collapsedForContent" />
        <!-- 客户端下载入口（后台未配置安装包时组件自身不渲染） -->
        <div class="shrink-0 px-3 pb-1">
          <client-download-button :collapsed="collapsedForContent" />
        </div>
        <!-- 账号设置 - 固定在底部，不随滚动 -->
        <div class="shrink-0 border-t border-border-c px-3 py-3">
          <a-dropdown v-if="isLoggedIn" position="tl" trigger="click">
            <!-- 账号区：对齐原型（头像方块 + 用户名/会员·算力 单列 + 菜单箭头） -->
            <div
              class="flex w-full cursor-pointer items-center gap-2.5 rounded-[var(--aicss-radius)] transition-colors hover:bg-surface-2"
              :class="collapsedForContent ? 'justify-center px-1 py-1' : 'px-2 py-2'"
            >
              <!-- 头像：粉底圆角方块 -->
              <span
                class="flex h-10 w-10 shrink-0 items-center justify-center overflow-hidden rounded-[var(--aicss-radius)] bg-linear-to-br from-brand to-brand-text text-white shadow-[var(--aicss-shadow-card)]"
              >
                <img
                  v-if="getUserAvatarUrl(accountStore.account.avatar, accountStore.account.name)"
                  :src="getUserAvatarUrl(accountStore.account.avatar, accountStore.account.name)"
                  :alt="accountStore.account.name"
                  class="h-full w-full object-cover"
                />
                <icon-user v-else class="h-5 w-5" />
              </span>

              <!-- 文本（折叠态隐藏） -->
              <div v-show="!collapsedForContent" class="min-w-0 flex-1">
                <p class="truncate text-sm font-medium text-text">{{ accountStore.account.name }}</p>
                <!-- 会员等级（独立一行）：试用/普通会员用「√ 徽章盾」，付费/高级会员用「宝石」 -->
                <p
                  v-if="isMember"
                  class="mt-0.5 flex items-center gap-1 whitespace-nowrap text-xs text-muted"
                >
                  <!-- √ 徽章盾（试用 / 普通会员） -->
                  <svg
                    v-if="memberLevel?.tier === 'basic'"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                    class="h-3.5 w-3.5 shrink-0 text-brand-text"
                    aria-hidden="true"
                  >
                    <path d="M3.85 8.62a4 4 0 0 1 4.78-4.77 4 4 0 0 1 6.74 0 4 4 0 0 1 4.78 4.78 4 4 0 0 1 0 6.74 4 4 0 0 1-4.77 4.78 4 4 0 0 1-6.75 0 4 4 0 0 1-4.78-4.77 4 4 0 0 1 0-6.76Z" />
                    <path d="m9 12 2 2 4-4" />
                  </svg>
                  <!-- 宝石（Pro / 高级会员） -->
                  <svg
                    v-else
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                    class="h-3.5 w-3.5 shrink-0 text-brand-text"
                    aria-hidden="true"
                  >
                    <path d="M6 3h12l4 6-10 13L2 9Z" />
                    <path d="M11 3 8 9l4 13 4-13-3-6" />
                    <path d="M2 9h20" />
                  </svg>
                  <span class="truncate font-medium text-brand-text">{{ memberLevel?.label }}</span>
                </p>
                <!-- 算力值（独立一行）· 图标与会员中心「算力值」一致（闪电） -->
                <p class="mt-0.5 flex items-center gap-1 whitespace-nowrap text-xs text-muted">
                  <svg
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                    class="h-3.5 w-3.5 shrink-0 text-amber-500"
                    aria-hidden="true"
                  >
                    <polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2" />
                  </svg>
                  <span class="truncate">{{ formatCredit(creditBalance) }}</span>
                </p>
              </div>

              <!-- 菜单箭头（折叠态隐藏） -->
              <span
                v-show="!collapsedForContent"
                class="flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-muted transition-colors hover:bg-surface-2 hover:text-text"
              >
                <icon-right class="h-4 w-4" />
              </span>
            </div>
            <template #content>
              <a-doption v-if="desktopAppModeAvailable" @click="switchToWidget">
                <template #icon>
                  <icon-computer />
                </template>
                {{ $t('layout.account.switchToWidget') }}
              </a-doption>
              <a-doption @click="settingModalVisible = true">
                <template #icon>
                  <icon-settings />
                </template>
                {{ $t('layout.account.settings') }}
              </a-doption>
              <a-doption @click="handleLogout">
                <template #icon>
                  <icon-poweroff />
                </template>
                {{ $t('layout.account.logout') }}
              </a-doption>
            </template>
          </a-dropdown>
          <div v-show="!isLoggedIn" class="p-1.5 w-full">
            <a-button long class="rounded-[var(--aicss-radius)]" @click="goHomeAndOpenLogin">
              {{ $t('layout.account.login') }}
            </a-button>
          </div>
        </div>
      </div>
    </a-layout-sider>
    <!-- 侧栏宽度拖动手柄：贴侧栏右缘的细条，悬停/聚焦时显示高亮线 -->
    <div
      v-if="!isMobileViewport && !sidebarCollapsed"
      class="sidebar-resize-handle"
      role="separator"
      aria-orientation="vertical"
      :aria-label="t('layout.sidebar.resizeWidth')"
      :title="t('layout.sidebar.resizeWidth')"
      tabindex="0"
      data-testid="sidebar-resize-handle"
      @pointerdown="startSidebarResize"
      @keydown.left.prevent="nudgeSidebarWidth(-16)"
      @keydown.right.prevent="nudgeSidebarWidth(16)"
      @dblclick="resetSidebarWidth"
    />
    <!-- 侧栏折叠/展开把手：贴侧栏右缘、垂直居中（桌面端） -->
    <button
      v-if="!isMobileViewport"
      type="button"
      class="sidebar-collapse-handle"
      :class="{ 'is-collapsed': sidebarCollapsed }"
      :title="sidebarCollapsed ? t('layout.sidebar.expand') : t('layout.sidebar.collapse')"
      :aria-label="sidebarCollapsed ? t('layout.sidebar.expand') : t('layout.sidebar.collapse')"
      @click="sidebarCollapsed = !sidebarCollapsed"
    >
      <icon-left v-if="!sidebarCollapsed" class="h-3.5 w-3.5" style="position: relative; z-index: 1" />
      <icon-right v-else class="h-3.5 w-3.5" style="position: relative; z-index: 1" />
    </button>
    <div
      v-if="isMobileViewport && !sidebarCollapsed"
      class="sidebar-mobile-scrim"
      @click="sidebarCollapsed = true"
    />
    <!-- 移动端浮动菜单按钮（唤出侧栏抽屉） -->
    <button
      v-if="isMobileViewport && sidebarCollapsed"
      class="mobile-menu-fab"
      aria-label="打开导航菜单"
      @click="sidebarCollapsed = false"
    >
      <icon-list class="h-5 w-5" />
    </button>
    <!-- 右侧内容 -->
    <a-layout-content
      class="layout-workspace"
      :style="{
        marginLeft: isMobileViewport ? '0px' : `${sidebarWidth - 8}px`,
        height: 'auto',
        flex: '1 1 0',
        minHeight: '0',
      }"
    >
      <!-- 工作区：中间内容 + 右侧工作台是两张并列卡片，左侧栏包裹在外层（ZCode 式） -->
      <div class="workspace-main-card">
        <div class="layout-main">
          <router-view v-slot="{ Component }">
            <keep-alive include="HomeView">
              <component :is="Component" :key="route.path" class="flex-1 min-h-0" />
            </keep-alive>
          </router-view>
        </div>
      </div>
      <!-- 全局右侧工作台（所有页面共享：文件中心等也可打开预览/编辑） -->
      <WorkbenchDock />
    </a-layout-content>
    <!-- 设置模态窗 -->
    <setting-modal v-model:visible="settingModalVisible" :initial-tab="settingModalInitialTab" />
    <!-- 最近对话全局 Popover -->
    <recent-conversations-global-popover
      v-if="popoverVisible && popoverData"
      :conversations="popoverData.conversations"
      :loading="popoverData.loading"
      :style="{
        position: 'fixed',
        top: `${popoverPosition.top}px`,
        left: `${popoverPosition.left}px`,
      }"
    />
  </div>
</template>

<style scoped>
/* 工作区：外层是页面底色，中间内容与右侧工作台是两张并列卡片（参考 ZCode 布局，
   左侧栏包裹在外层）。左侧栏仍是 fixed + 既有折叠动效，只通过 margin-left 让位。 */
.layout-workspace {
  display: flex !important;
  flex-direction: row !important;
  gap: 8px;
  padding: 8px;
  min-height: 0;
  height: 100%;
  overflow: hidden;
  background: var(--aicss-bg, #f7f8fa);
  box-sizing: border-box;
  /* 收起/展开与拖动时，内容区同步让位，避免侧栏已动画而正文瞬移 */
  transition: margin-left 260ms cubic-bezier(0.4, 0, 0.2, 1);
}

/* 中间内容卡片：圆角 + 边框 + 卡片阴影，内部滚动由页面自己负责 */
.workspace-main-card {
  display: flex;
  flex-direction: column;
  flex: 1 1 0;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: var(--aicss-radius, 12px);
  background: var(--aicss-surface, #fff);
  box-shadow: var(--aicss-shadow-card);
}

.layout-main {
  display: flex;
  flex-direction: column;
  flex: 1 1 0;
  min-height: 0;
  width: 100%;
}

@media (max-width: 1279px) {
  /* 移动端/平板满屏态；桌面客户端（html.is-desktop，窗口最小 940）豁免，
     否则小窗口会掉卡片样式（2026-12-12 实测） */
  html:not(.is-desktop) .layout-workspace {
    gap: 0;
    padding: 0;
  }
  html:not(.is-desktop) .workspace-main-card {
    border: none;
    border-radius: 0;
    box-shadow: none;
  }
}

.sidebar-sider {
  /* 侧栏自身四角圆角（与左侧内容圆角一致），右侧边界随圆角收口，
     不再是一条从顶到底的直边 */
  border-radius: var(--aicss-radius);
  transition:
    width 260ms cubic-bezier(0.4, 0, 0.2, 1),
    transform 240ms cubic-bezier(0.32, 0.72, 0, 1);
}

/* 侧栏内容与宽度动画同步淡出/淡入：先淡出 → 中点换布局 → 再淡入 */
.sidebar-content-fade {
  transition: opacity 120ms ease;
  will-change: opacity;
}
.sidebar-content-fade.is-content-hidden {
  opacity: 0;
  pointer-events: none;
}
@media (prefers-reduced-motion: reduce) {
  .sidebar-content-fade {
    transition: none;
  }
}

/* 侧栏宽度拖动手柄：只是一条透明的命中带，视觉反馈是一条高亮细线 */
.sidebar-resize-handle {
  position: fixed;
  top: 16px;
  bottom: 16px;
  left: calc(var(--sidebar-edge, 272px) - 4px);
  width: 8px;
  z-index: 19;
  cursor: col-resize;
  touch-action: none;
  transition: left 260ms cubic-bezier(0.4, 0, 0.2, 1);
}
.sidebar-resize-handle::after {
  content: '';
  position: absolute;
  inset-block: 0;
  left: 50%;
  width: 2px;
  transform: translateX(-50%);
  border-radius: 9999px;
  background: transparent;
  transition: background-color 0.15s var(--aicss-ease);
}
.sidebar-resize-handle:hover::after,
.sidebar-resize-handle:focus-visible::after {
  background: color-mix(in srgb, var(--aicss-accent) 45%, transparent);
}
.sidebar-resize-handle:focus-visible {
  outline: none;
}

/* 侧栏折叠/展开把手：左端骑住侧栏右缘边线，与侧栏融为一体 */
.sidebar-collapse-handle {
  position: fixed;
  top: 50%;
  left: calc(var(--sidebar-edge, 272px) - 1px);
  transform: translateY(-50%);
  z-index: 20;
  display: flex;
  height: 44px;
  width: 22px;
  align-items: center;
  justify-content: center;
  border-radius: 0 var(--aicss-radius) var(--aicss-radius) 0;
  border: 1px solid var(--aicss-border);
  border-left: none;
  /* 不透明白底与侧栏同色，盖住被把手覆盖的那一段侧栏边线 */
  background: var(--aicss-surface);
  color: var(--aicss-muted);
  cursor: pointer;
  box-shadow: 2px 0 8px rgba(233, 30, 99, 0.08);
  transition:
    left 260ms cubic-bezier(0.4, 0, 0.2, 1),
    color 0.18s var(--aicss-ease),
    border-color 0.18s var(--aicss-ease),
    box-shadow 0.18s var(--aicss-ease);
  padding: 0;
}
.sidebar-collapse-handle::before {
  /* 悬停渐显层：从透明渐变到浅粉，箭头使用深粉保持对比 */
  content: '';
  position: absolute;
  inset: 0;
  z-index: 0;
  border-radius: 0 var(--aicss-radius) var(--aicss-radius) 0;
  background: linear-gradient(
    90deg,
    transparent 0%,
    color-mix(in srgb, var(--aicss-accent) 14%, transparent) 35%,
    color-mix(in srgb, var(--aicss-accent) 30%, white) 100%
  );
  opacity: 0;
  transition: opacity 0.18s var(--aicss-ease);
  pointer-events: none;
}
.sidebar-collapse-handle:hover::before {
  opacity: 1;
}
.sidebar-collapse-handle:hover {
  border-color: color-mix(in srgb, var(--aicss-accent) 40%, white);
  color: var(--aicss-accent-text);
  box-shadow: 2px 0 10px color-mix(in srgb, var(--aicss-accent) 20%, transparent);
}
.sidebar-collapse-handle:focus-visible {
  outline: 2px solid var(--aicss-accent-soft);
  outline-offset: 2px;
}

/* 拖动过程中关闭过渡：宽度跟手，不产生「拖完再追一帧」的滞后 */
.is-sidebar-resizing .sidebar-sider,
.is-sidebar-resizing .layout-workspace,
.is-sidebar-resizing .sidebar-collapse-handle,
.is-sidebar-resizing .sidebar-resize-handle {
  transition: none;
}
:global(body.sidebar-resizing) {
  user-select: none;
  cursor: col-resize;
}
:global(body.sidebar-resizing *) {
  cursor: col-resize !important;
}

/* 移动端浮动菜单按钮 */
.mobile-menu-fab {
  position: fixed;
  left: 12px;
  bottom: 24px;
  z-index: 25;
  display: flex;
  height: 44px;
  width: 44px;
  align-items: center;
  justify-content: center;
  border-radius: var(--aicss-radius);
  background: var(--aicss-accent);
  color: #fff;
  box-shadow: var(--aicss-shadow-elevated);
  border: none;
  cursor: pointer;
  transition:
    background-color 0.18s var(--aicss-ease),
    transform 0.18s var(--aicss-ease);
}
.mobile-menu-fab:hover {
  background: var(--aicss-accent-text);
}
.mobile-menu-fab:active {
  transform: scale(0.94);
}
.mobile-menu-fab:focus-visible {
  outline: 2px solid var(--aicss-ring, var(--aicss-accent));
  outline-offset: 2px;
}

.sidebar-sider--mobile {
  box-shadow: 4px 0 24px rgba(233, 30, 99, 0.08);
}

.sidebar-mobile-scrim {
  position: fixed;
  inset: 0;
  z-index: 30;
  background: rgba(233, 30, 99, 0.2);
  -webkit-backdrop-filter: blur(2px);
  backdrop-filter: blur(2px);
}

.layout-workspace {
  /* Arco 的 .arco-layout-content 会把 display 重置为 block，覆盖模板上的 flex 类；
     这里显式恢复 flex 行布局，否则长会话会把内容撑到视口外
     （2026-10-21 真机复现：20 条消息时 textarea y=33795）。 */
  will-change: margin-left;
  height: auto !important;
  flex: 1 1 0 !important;
  min-height: 0 !important;
}

/* 隐藏滚条 */
.scrollbar-hide::-webkit-scrollbar {
  display: none;
}

.scrollbar-hide {
  -ms-overflow-style: none;
  scrollbar-width: none;
}
</style>
