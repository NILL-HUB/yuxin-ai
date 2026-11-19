<template>
  <div class="wv-root" :class="{ 'is-expanded': expanded }">
    <!-- 头部：收起=胶囊，展开=面板顶栏（同一块，主题色，切换零跳变） -->
    <div class="wv-head" style="-webkit-app-region: drag">
      <span class="wv-brand">钰</span>
      <div class="wv-who">
        <span class="wv-title">小钰</span>
        <span class="wv-sub">{{ statusText }}</span>
      </div>
      <div class="wv-actions" style="-webkit-app-region: no-drag">
        <button
          v-if="expanded && loggedIn"
          type="button"
          class="wv-icon"
          :title="t('widget.chat.newChat')"
          @click="startNewChat"
        >
          ＋
        </button>
        <button
          v-if="expanded && loggedIn"
          type="button"
          class="wv-icon wv-bell"
          :class="{ 'has-badge': pendingCount > 0 }"
          :title="t('widget.approvals.pending')"
          @click="switchTab('approvals')"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M18 8a6 6 0 1 0-12 0c0 5-2 6.5-2 6.5h16S18 13 18 8Z" />
            <path d="M10.3 18a2 2 0 0 0 3.4 0" />
          </svg>
          <span v-if="pendingCount > 0" class="wv-badge">{{ pendingCount > 99 ? '99+' : pendingCount }}</span>
        </button>
        <button
          type="button"
          class="wv-icon wv-collapse"
          :class="{ 'is-up': expanded }"
          :title="expanded ? t('widget.collapse') : t('widget.expand')"
          @click="toggleExpanded(!expanded)"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M6 9l6 6 6-6" />
          </svg>
        </button>
      </div>
    </div>

    <template v-if="expanded">
      <!-- 未登录：组件内登录（账号密码 + 新环境验证码），成功后留在组件态 -->
      <WidgetLoginView
        v-if="!loggedIn"
        @logged-in="onLoggedIn"
        @full-login="goLogin"
      />

      <template v-else>
        <!-- 视图切换 -->
        <div class="wv-tabs">
          <button
            v-for="tab in tabs"
            :key="tab.key"
            type="button"
            class="wv-tab"
            :class="{ on: activeTab === tab.key }"
            @click="switchTab(tab.key)"
          >
            <span class="wv-tab-label">{{ t(tab.labelKey) }}</span>
            <span v-if="tab.key === 'approvals' && pendingCount > 0" class="wv-tab-badge">{{ pendingCount }}</span>
          </button>
        </div>

        <div class="wv-body">
          <WidgetChatView
            v-show="activeTab === 'chat'"
            ref="chatView"
            :device-id="''"
            @sent="onChatSent"
          />
          <WidgetSessionsView
            v-if="visited.sessions"
            v-show="activeTab === 'sessions'"
            :active-id="currentConversationId"
            :visible="activeTab === 'sessions'"
            @open="openConversation"
            @new="startNewChat"
            @full-panel="openFull"
            @renamed="refreshPending"
          />
          <WidgetApprovalsView
            v-if="visited.approvals"
            v-show="activeTab === 'approvals'"
            :visible="activeTab === 'approvals'"
            @resolved="refreshPending"
          />
          <WidgetMineView
            v-if="visited.mine"
            v-show="activeTab === 'mine' && mineView === 'root'"
            :visible="activeTab === 'mine' && mineView === 'root'"
            @replay="startTutorial"
            @full-panel="openFull"
            @devices="openDevices"
            @logged-out="onLoggedOut"
          />
          <!-- 设备管理在组件内闭环：不回落完整面板 -->
          <WidgetDevicesView
            v-if="mineView === 'devices'"
            v-show="activeTab === 'mine'"
            :visible="activeTab === 'mine' && mineView === 'devices'"
            @back="backToMine"
          />
        </div>
      </template>
    </template>

    <!-- 首次启动：二选一 -->
    <div v-if="choosing" class="wv-overlay">
      <div class="wv-choose">
        <div class="wv-choose-title">{{ t('widget.chooseTitle') }}</div>
        <div class="wv-choose-sub">{{ t('widget.chooseSub') }}</div>
        <button type="button" class="wv-option is-on" @click="chooseWidget">
          <span class="wv-option-ic">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <rect x="3" y="6" width="18" height="7" rx="3.5" />
              <path d="M7 18h10" />
            </svg>
          </span>
          <span class="wv-option-main">
            <span class="wv-option-title">
              {{ t('widget.chooseWidget') }}
              <em>{{ t('widget.chooseWidgetTag') }}</em>
            </span>
            <span class="wv-option-desc">{{ t('widget.chooseWidgetDesc') }}</span>
          </span>
        </button>
        <button type="button" class="wv-option" @click="chooseFull">
          <span class="wv-option-ic">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <rect x="3" y="4" width="18" height="16" rx="2.5" />
              <path d="M9 4v16" />
            </svg>
          </span>
          <span class="wv-option-main">
            <span class="wv-option-title">{{ t('widget.chooseFull') }}</span>
            <span class="wv-option-desc">{{ t('widget.chooseFullDesc') }}</span>
          </span>
        </button>
        <div class="wv-choose-actions">
          <button type="button" class="wv-btn ghost" @click="chooseWidget(true)">{{ t('widget.chooseLater') }}</button>
          <button type="button" class="wv-btn main" @click="chooseWidget()">{{ t('widget.chooseWidgetAction') }}</button>
        </div>
      </div>
    </div>

    <!-- 新手教程（4 步） -->
    <div v-else-if="tutorialStep" class="wv-overlay">
      <div class="wv-coach">
        <div class="wv-coach-step">{{ t('widget.stepOf', { n: tutorialStep, total: 4 }) }}</div>
        <div class="wv-coach-title">{{ tutorialTitle }}</div>
        <div class="wv-coach-desc">{{ tutorialDesc }}</div>
        <div class="wv-coach-actions">
          <div class="wv-dots">
            <i v-for="dot in 4" :key="dot" :class="{ 'is-on': dot === tutorialStep }" />
          </div>
          <button type="button" class="wv-btn ghost" @click="finishTutorial">{{ t('widget.skip') }}</button>
          <button type="button" class="wv-btn main" @click="nextTutorial">
            {{ tutorialStep >= 4 ? t('widget.start') : t('widget.next') }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * PC 客户端组件（`/widget`，Electron 无边框置顶窗口）· 完全体。
 *
 * 组件内闭环：对话 / 会话 / 审批 / 我的 都在本窗口完成，不回落完整面板；
 * 只有「更多功能（知识库/应用/工作流/会话批量管理）」与「去登录」会切完整面板。
 *
 * 头部与展开面板共用同一块主题底色（accent 10% + surface），收起/展开零跳变；
 * 窗口展开时可拖动边缘调整尺寸（主进程记忆），收起锁定为胶囊。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { getToolConfirmations } from '@/shared/services/tool-confirmation'
import { AUTH_REQUIRED_EVENT } from '@/shared/utils/request'
import { getStoredCredential } from '@/shared/utils/auth'
import { getDesktopAppModeBridge, isDesktopAppModeAvailable } from '@/shared/utils/desktop-app-mode'
import WidgetChatView from './views/WidgetChatView.vue'
import WidgetSessionsView from './views/WidgetSessionsView.vue'
import WidgetApprovalsView from './views/WidgetApprovalsView.vue'
import WidgetMineView from './views/WidgetMineView.vue'
import WidgetDevicesView from './views/WidgetDevicesView.vue'
import WidgetLoginView from './views/WidgetLoginView.vue'

type TabKey = 'chat' | 'sessions' | 'approvals' | 'mine'

const { t } = useI18n()
const bridge = getDesktopAppModeBridge()

const expanded = ref(false)
const loggedIn = ref(Boolean(getStoredCredential()))
const activeTab = ref<TabKey>('chat')
const mineView = ref<'root' | 'devices'>('root')
const visited = ref<Record<TabKey, boolean>>({
  chat: true,
  sessions: false,
  approvals: false,
  mine: false,
})

const choosing = ref(false)
const tutorialStep = ref(0)
const pendingCount = ref(0)
const currentConversationId = ref('')
const chatView = ref<InstanceType<typeof WidgetChatView> | null>(null)

let pollTimer: number | null = null
let offReplay: (() => void) | null = null
let offMode: (() => void) | null = null
let offNavigate: (() => void) | null = null

const tabs: Array<{ key: TabKey; labelKey: string }> = [
  { key: 'chat', labelKey: 'widget.tabs.chat' },
  { key: 'sessions', labelKey: 'widget.tabs.sessions' },
  { key: 'approvals', labelKey: 'widget.tabs.approvals' },
  { key: 'mine', labelKey: 'widget.tabs.mine' },
]

const statusText = computed(() => {
  if (!loggedIn.value) return t('widget.needLogin')
  return tutorialStep.value ? t('widget.stepOf', { n: tutorialStep.value, total: 4 }) : t('widget.online')
})

const tutorialTitle = computed(() => {
  const map = [
    'widget.tutorial1Title',
    'widget.tutorial2Title',
    'widget.tutorial3Title',
    'widget.tutorial4Title',
  ]
  return t(map[Math.min(tutorialStep.value, 4) - 1] || map[0])
})

const tutorialDesc = computed(() => {
  const map = [
    'widget.tutorial1Desc',
    'widget.tutorial2Desc',
    'widget.tutorial3Desc',
    'widget.tutorial4Desc',
  ]
  return t(map[Math.min(tutorialStep.value, 4) - 1] || map[0])
})

const toggleExpanded = (next: boolean) => {
  expanded.value = next
  void bridge?.setWidgetExpanded?.(next)
}

const switchTab = (key: TabKey) => {
  activeTab.value = key
  visited.value[key] = true
  // 切回「我的」时回到根视图，不停在上次的设备子页。
  mineView.value = 'root'
}

const onChatSent = (conversationId: string) => {
  currentConversationId.value = conversationId
}

const openConversation = async (item: { id: string }) => {
  await chatView.value?.openConversation(item.id)
  currentConversationId.value = item.id
  switchTab('chat')
}

const startNewChat = () => {
  chatView.value?.startNew()
  currentConversationId.value = ''
  switchTab('chat')
}

const openFull = () => openInFull('/home')

/** 设备管理：在组件内打开子视图（不回落完整面板）。 */
const openDevices = () => {
  mineView.value = 'devices'
}

const backToMine = () => {
  mineView.value = 'root'
}

const goLogin = () => openInFull('/auth/login')

/** 组件内登录成功：留在组件态并刷新数据，不切完整面板。 */
const onLoggedIn = () => {
  loggedIn.value = true
  activeTab.value = 'chat'
  visited.value.chat = true
  void refreshPending()
}

/** 退出登录：留在组件并显示登录框（不跳完整面板）。 */
const onLoggedOut = () => {
  loggedIn.value = false
  activeTab.value = 'chat'
}

const openInFull = (target: string | { path: string; query?: Record<string, string> }) => {
  void bridge?.openInFullPanel?.(target)
}

const refreshPending = async () => {
  if (!loggedIn.value) {
    pendingCount.value = 0
    return
  }
  try {
    const resp = await getToolConfirmations({ status: 'pending', page_size: 1 })
    pendingCount.value = Number((resp as { total?: number }).total || 0)
  } catch {
    pendingCount.value = 0
  }
}

const chooseWidget = (skipTutorial = false) => {
  choosing.value = false
  void bridge?.completeAppOnboarding?.({ mode: 'widget', tutorialDone: skipTutorial })
  if (!skipTutorial) tutorialStep.value = 1
}

const chooseFull = () => {
  choosing.value = false
  void bridge?.completeAppOnboarding?.({ mode: 'full', tutorialDone: true })
  void bridge?.switchAppMode?.('full')
}

const nextTutorial = () => {
  if (tutorialStep.value >= 4) {
    finishTutorial()
    return
  }
  tutorialStep.value += 1
}

const finishTutorial = () => {
  tutorialStep.value = 0
  void bridge?.completeAppOnboarding?.({ mode: 'widget', tutorialDone: true })
}

const startTutorial = () => {
  choosing.value = false
  tutorialStep.value = 1
  switchTab('chat')
  toggleExpanded(true)
}

const bootstrap = async () => {
  if (!isDesktopAppModeAvailable()) return
  const state = await bridge?.getAppMode?.()
  if (!state) return
  if (!state.chosen) {
    choosing.value = true
    return
  }
  if (!state.tutorialDone) tutorialStep.value = 1
}

/** 凭证过期（任一请求 401）：清登录态并就地显示登录框，不跳整页登录。 */
const onAuthRequired = () => {
  loggedIn.value = false
  activeTab.value = 'chat'
  expanded.value = true
  void bridge?.setWidgetExpanded?.(true)
}

onMounted(() => {
  document.documentElement.classList.add('widget-mode')
  document.body.classList.add('widget-mode')
  window.addEventListener(AUTH_REQUIRED_EVENT, onAuthRequired)
  void bootstrap()
  // 未登录时直接展开到登录框（收起态只有头部，用户看不到登录入口）
  if (!loggedIn.value) {
    expanded.value = true
    void bridge?.setWidgetExpanded?.(true)
  }
  void refreshPending()
  pollTimer = window.setInterval(refreshPending, 30_000)
  offMode = bridge?.onAppModeChanged?.((payload) => {
    if (payload.mode === 'widget') {
      void refreshPending()
      // 展开态以主进程为唯一权威（切回组件默认收起；手动展开/收起也会广播）
      expanded.value = Boolean((payload as { expanded?: boolean }).expanded)
    }
  }) || null
  offReplay = bridge?.onReplayTutorial?.(() => startTutorial()) || null
  offNavigate = bridge?.onNavigate?.(() => {
    // 主窗口才会消费导航；组件窗口仅保持数据新鲜
    void refreshPending()
  }) || null
})

onUnmounted(() => {
  window.removeEventListener(AUTH_REQUIRED_EVENT, onAuthRequired)
  document.documentElement.classList.remove('widget-mode')
  document.body.classList.remove('widget-mode')
  if (pollTimer) window.clearInterval(pollTimer)
  offReplay?.()
  offMode?.()
  offNavigate?.()
})
</script>

<style scoped>
/* 组件窗口透明：只有头部与面板有底色 */
:global(html.widget-mode),
:global(html.widget-mode body),
:global(html.widget-mode #app) {
  background: transparent !important;
  overflow: hidden;
}

.wv-root {
  height: 100vh;
  display: flex;
  flex-direction: column;
  color: var(--aicss-text);
  font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', sans-serif);
  border-radius: 32px;
  overflow: hidden;
  background: var(--aicss-surface);
  border: 1px solid var(--aicss-border);
  box-shadow: 0 18px 46px rgba(0, 0, 0, 0.22);
}

/* 头部：主题色（accent 10% + surface）；收起与展开共用，切换零跳变 */
.wv-head {
  flex: 0 0 auto;
  height: 54px;
  padding: 0 8px 0 12px;
  display: flex;
  align-items: center;
  gap: 9px;
  background: color-mix(in srgb, var(--aicss-accent) 10%, var(--aicss-surface));
  border-bottom: 1px solid transparent;
  user-select: none;
}
.is-expanded .wv-head {
  border-bottom-color: var(--aicss-border);
}
.wv-brand {
  width: 24px;
  height: 24px;
  border-radius: 8px;
  display: grid;
  place-items: center;
  background: linear-gradient(135deg, var(--aicss-accent), color-mix(in srgb, var(--aicss-accent) 55%, var(--color-white)));
  color: var(--color-white);
  font-size: 11px;
  font-weight: 800;
  flex: 0 0 auto;
}
.wv-who {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.wv-title {
  font-size: 13px;
  font-weight: 800;
  color: var(--aicss-text);
  line-height: 1.2;
}
.wv-sub {
  font-size: 10px;
  color: var(--aicss-accent-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wv-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 0 0 auto;
}
.wv-icon {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  border: 0;
  background: transparent;
  color: var(--aicss-text-2);
  display: grid;
  place-items: center;
  cursor: pointer;
  font: inherit;
  font-size: 16px;
  font-weight: 700;
  position: relative;
}
.wv-icon:hover {
  background: color-mix(in srgb, var(--aicss-accent) 12%, transparent);
}
.wv-icon svg {
  width: 16px;
  height: 16px;
}
.wv-badge {
  position: absolute;
  top: -1px;
  right: -2px;
  min-width: 15px;
  height: 15px;
  padding: 0 4px;
  border-radius: 999px;
  background: var(--aicss-warning);
  color: #fff;
  font-size: 9px;
  font-weight: 800;
  display: grid;
  place-items: center;
}
.wv-collapse svg {
  transition: transform 0.18s ease;
}
.wv-collapse.is-up svg {
  transform: rotate(180deg);
}

/* 视图 tabs */
.wv-tabs {
  flex: 0 0 auto;
  display: flex;
  gap: 6px;
  margin: 10px 12px 0;
  padding: 4px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
}
.wv-tab {
  flex: 1;
  height: 32px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--aicss-muted);
  font: inherit;
  font-size: 11.5px;
  font-weight: 600;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  cursor: pointer;
}
.wv-tab.on {
  background: var(--aicss-surface);
  color: var(--aicss-accent-text);
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.07);
}
.wv-tab-badge {
  min-width: 15px;
  height: 15px;
  padding: 0 4px;
  border-radius: 999px;
  background: var(--aicss-warning);
  color: #fff;
  font-size: 9px;
  font-weight: 800;
  display: grid;
  place-items: center;
}

.wv-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

/* 首次选择 / 教程 */
.wv-overlay {
  position: fixed;
  inset: 0;
  background: rgba(10, 15, 22, 0.6);
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding: 70px 10px 10px;
  z-index: 10;
}
.wv-choose {
  width: 100%;
  border-radius: 18px;
  background: var(--aicss-surface);
  border: 1px solid var(--aicss-border);
  box-shadow: 0 24px 60px rgba(0, 0, 0, 0.4);
  padding: 18px;
}
.wv-choose-title {
  font-size: 16px;
  font-weight: 800;
  color: var(--aicss-text);
}
.wv-choose-sub {
  margin-top: 6px;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--aicss-muted);
}
.wv-option {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  width: 100%;
  margin-top: 12px;
  padding: 12px;
  border-radius: 13px;
  border: 1.5px solid var(--aicss-border);
  background: var(--aicss-surface);
  text-align: left;
  cursor: pointer;
}
.wv-option.is-on {
  border-color: var(--aicss-accent);
  background: var(--aicss-accent-soft);
}
.wv-option-ic {
  width: 36px;
  height: 36px;
  border-radius: 11px;
  background: var(--aicss-surface);
  display: grid;
  place-items: center;
  color: var(--aicss-accent-text);
  flex: 0 0 auto;
}
.wv-option-ic svg {
  width: 18px;
  height: 18px;
}
.wv-option-main {
  flex: 1;
  min-width: 0;
}
.wv-option-title {
  font-size: 13px;
  font-weight: 800;
  color: var(--aicss-text);
}
.wv-option-title em {
  font-style: normal;
  font-size: 9.5px;
  font-weight: 700;
  color: var(--color-white);
  background: var(--aicss-accent);
  border-radius: 999px;
  padding: 2px 7px;
  margin-left: 6px;
}
.wv-option-desc {
  display: block;
  margin-top: 4px;
  font-size: 11px;
  line-height: 1.55;
  color: var(--aicss-muted);
}
.wv-choose-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 16px;
}
.wv-coach {
  width: 100%;
  border-radius: 16px;
  background: var(--aicss-surface);
  border: 1px solid var(--aicss-border);
  box-shadow: 0 24px 60px rgba(0, 0, 0, 0.4);
  padding: 16px 18px;
}
.wv-coach-step {
  font-size: 10px;
  font-weight: 700;
  color: var(--aicss-accent-text);
  letter-spacing: 0.06em;
}
.wv-coach-title {
  margin-top: 5px;
  font-size: 15px;
  font-weight: 800;
  color: var(--aicss-text);
}
.wv-coach-desc {
  margin-top: 6px;
  font-size: 11.5px;
  line-height: 1.65;
  color: var(--aicss-text-2);
}
.wv-coach-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 14px;
}
.wv-dots {
  display: flex;
  gap: 5px;
  flex: 1;
}
.wv-dots i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--aicss-border-strong);
}
.wv-dots i.is-on {
  width: 18px;
  border-radius: 999px;
  background: var(--aicss-accent);
}
.wv-btn {
  padding: 8px 16px;
  border-radius: 999px;
  border: 0;
  font: inherit;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.wv-btn.ghost {
  background: transparent;
  color: var(--aicss-muted);
}
.wv-btn.main {
  background: var(--aicss-accent);
  color: var(--color-white);
}
</style>
