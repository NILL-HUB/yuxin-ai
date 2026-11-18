<template>
  <div class="wv-root" :class="{ 'is-expanded': expanded }">
    <!-- 胶囊：整条可拖动（按钮区 no-drag）；点击空白处展开 -->
    <div class="wv-pill" :class="{ 'is-coaching': tutorialStep > 0 }" style="-webkit-app-region: drag">
      <span class="wv-dot">钰</span>
      <button
        v-if="!expanded"
        type="button"
        class="wv-ph"
        style="-webkit-app-region: no-drag"
        @click="toggleExpanded(true)"
      >
        {{ draft || t('widget.placeholder') }}
      </button>
      <input
        v-else
        ref="inputEl"
        v-model="draft"
        class="wv-input"
        style="-webkit-app-region: no-drag"
        :placeholder="t('widget.inputPlaceholder')"
        @keyup.enter="send"
      />

      <button
        type="button"
        class="wv-mic"
        :class="{ 'is-rec': recording }"
        style="-webkit-app-region: no-drag"
        :title="t('widget.inputPlaceholder')"
        @pointerdown.prevent="startRecord"
        @pointerup.prevent="stopRecord"
        @pointercancel.prevent="cancelRecord"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <rect x="9" y="3" width="6" height="11" rx="3" />
          <path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3" />
        </svg>
      </button>

      <button
        type="button"
        class="wv-bell"
        :class="{ 'has-badge': pendingCount > 0 }"
        style="-webkit-app-region: no-drag"
        :title="t('widget.approvals')"
        @click="openApprovals"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M18 8a6 6 0 1 0-12 0c0 5-2 6.5-2 6.5h16S18 13 18 8Z" />
          <path d="M10.3 18a2 2 0 0 0 3.4 0" />
        </svg>
        <span v-if="pendingCount > 0" class="wv-badge">{{ pendingCount > 99 ? '99+' : pendingCount }}</span>
      </button>

      <button
        type="button"
        class="wv-avatar"
        style="-webkit-app-region: no-drag"
        :title="t('widget.switchToWidget')"
        @click="openAccount"
      >
        {{ initial }}
      </button>

      <button
        type="button"
        class="wv-chev"
        :class="{ 'is-up': expanded }"
        style="-webkit-app-region: no-drag"
        :title="expanded ? t('widget.collapse') : t('widget.expand')"
        @click="toggleExpanded(!expanded)"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M6 9l6 6 6-6" />
        </svg>
      </button>
    </div>

    <!-- 面板：输入 / 最近会话 / 快捷 -->
    <div v-if="expanded" class="wv-panel">
      <div v-if="!loggedIn" class="wv-login">
        <p class="wv-login-title">{{ t('widget.needLogin') }}</p>
        <p class="wv-login-desc">{{ t('widget.needLoginDesc') }}</p>
        <button type="button" class="wv-btn main" @click="goLogin">{{ t('widget.goLogin') }}</button>
      </div>
      <template v-else>
      <div class="wv-section">
        <div class="wv-section-title">{{ t('widget.recent') }}</div>
        <button
          v-for="item in recent"
          :key="item.id"
          type="button"
          class="wv-row"
          @click="openRecent(item)"
        >
          <span class="wv-row-ic" :class="{ 'is-device': Boolean(item.desktop_device_id) }" />
          <span class="wv-row-main">
            <span class="wv-row-name">{{ displayName(item) }}</span>
            <span class="wv-row-meta">{{ placeLabel(item) }} · {{ relativeTime(item.latest_message_at) }}</span>
          </span>
          <span v-if="item.is_running" class="wv-badge-run">运行中</span>
          <span v-else class="wv-badge-done">已完成</span>
        </button>
        <p v-if="!recent.length" class="wv-empty">{{ t('widget.emptyRecent') }}</p>
      </div>

      <div class="wv-quick">
        <button type="button" class="wv-qbtn primary" @click="openHome">{{ t('widget.newChat') }}</button>
        <button type="button" class="wv-qbtn" @click="openAllSessions">{{ t('widget.allSessions') }}</button>
        <button type="button" class="wv-qbtn" @click="openApprovals">
          {{ t('widget.approvals') }}<template v-if="pendingCount > 0"> {{ pendingCount }}</template>
        </button>
      </div>

      </template>
      <div class="wv-foot">
        <span class="wv-hint">{{ t('widget.hint') }}</span>
        <button type="button" class="wv-full-link" @click="switchToFull">
          {{ t('widget.expandPanel') }} →
        </button>
      </div>
    </div>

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
      <div class="wv-coach" :class="`step-${tutorialStep}`">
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
 * PC 客户端组件（`/widget`，Electron 无边框置顶窗口）。
 *
 * 与完整面板**互斥**：本页面只负责轻入口（输入/语音/最近会话/待办），
 * 任何需要长对话或管理的动作都通过 `openInFullPanel` 切回完整面板并导航，
 * 不在组件内维护第二套对话页。
 *
 * Web 构建不会进入本页（路由守卫按 isDesktopAppModeAvailable 拦截）。
 */
import { computed, onMounted, onUnmounted, ref, nextTick } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import AudioRecorder from 'js-audio-recorder'

import { homeRoute } from '@/shared/services/assistant-agent'
import { getRecentConversations } from '@/shared/services/conversation'
import { getToolConfirmations } from '@/shared/services/tool-confirmation'
import type { RecentConversation } from '@/shared/models/conversation'
import { useAudioToText } from '@/shared/hooks/use-audio'
import storage from '@/shared/utils/storage'
import { useAccountStore } from '@/shared/stores/account'
import { getDesktopAppModeBridge, isDesktopAppModeAvailable } from '@/shared/utils/desktop-app-mode'
import { getStoredCredential } from '@/shared/utils/auth'
import { DEFAULT_CONVERSATION_NAME, displayConversationName } from '@/shared/utils/conversation-display'

type SessionItem = RecentConversation & { is_running?: boolean }
type RecorderLike = {
  start: () => Promise<unknown> | unknown
  stop: () => Promise<unknown> | unknown
  getWAVBlob: () => Blob
}

const HOME_DRAFT_KEY = 'draft:home:query'

const { t } = useI18n()
const accountStore = useAccountStore()
const { text: audioText, handleAudioToText } = useAudioToText()
const bridge = getDesktopAppModeBridge()

const expanded = ref(false)
const draft = ref('')
const inputEl = ref<HTMLInputElement | null>(null)
const recent = ref<SessionItem[]>([])
const pendingCount = ref(0)
const recording = ref(false)

const choosing = ref(false)
const tutorialStep = ref(0)

let recorder: RecorderLike | null = null
let pollTimer: number | null = null
let offReplay: (() => void) | null = null
let offMode: (() => void) | null = null

const initial = computed(() => (accountStore.account.name || '?').trim().charAt(0))
/**
 * 登录态：未登录时组件不能渲染完整页面（否则全局守卫把登录页塞进 54px 窗口）。
 * 这里只做入口判断，接口 401 由各服务自行失败（静默）。
 */
const loggedIn = ref(Boolean(getStoredCredential()))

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

const displayName = (item: SessionItem) => {
  const name = item.name === DEFAULT_CONVERSATION_NAME ? '' : item.name
  return name || item.human_message || displayConversationName(item.name, t)
}

const placeLabel = (item: SessionItem) =>
  item.desktop_device_id ? t('mobile.place.unknownDevice') : t('mobile.place.cloud')

const relativeTime = (ts?: number | null) => {
  if (!ts) return ''
  const diff = Math.max(0, Math.floor(Date.now() / 1000) - ts)
  if (diff < 60) return `${diff} 秒前`
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`
  return `${Math.floor(diff / 86400)} 天前`
}

const toggleExpanded = (next: boolean) => {
  expanded.value = next
  void bridge?.setWidgetExpanded?.(next)
  if (next) {
    void nextTick(() => inputEl.value?.focus())
  }
}

const seedDraft = (text: string) => {
  const value = text.trim()
  if (!value) return
  storage.set(HOME_DRAFT_KEY, value)
}

const openInFull = (target: { path: string; query?: Record<string, string> } | string) => {
  void bridge?.openInFullPanel?.(target)
}

const send = async () => {
  if (!loggedIn.value) {
    goLogin()
    return
  }
  const text = draft.value.trim()
  if (!text) return
  draft.value = ''
  try {
    const response = await homeRoute(text)
    const data = response.data
    if (data.decision === 'resume' && data.conversation_id) {
      seedDraft(text)
      openInFull({ path: '/home', query: { conversation_id: data.conversation_id } })
      return
    }
    seedDraft(text)
    openInFull('/home')
  } catch {
    seedDraft(text)
    Message.error(t('widget.routeFailed'))
    openInFull('/home')
  }
}

const openRecent = (item: SessionItem) => {
  openInFull({ path: '/home', query: { conversation_id: item.id } })
}

const openHome = () => openInFull('/home')

const openAllSessions = () => openInFull('/search')

const openApprovals = () => openInFull('/approvals')

const openAccount = () => {
  if (!loggedIn.value) {
    goLogin()
    return
  }
  openInFull({ path: '/home', query: { settings: 'account' } })
}

const goLogin = () => {
  expanded.value = false
  void bridge?.setWidgetExpanded?.(false)
  void bridge?.openInFullPanel?.('/auth/login')
}

const switchToFull = () => {
  void bridge?.switchAppMode?.('full')
}

const chooseWidget = (skipTutorial = false) => {
  choosing.value = false
  void bridge?.completeAppOnboarding?.({
    mode: 'widget',
    tutorialDone: skipTutorial,
  })
  tutorialStep.value = skipTutorial ? 0 : 1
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

const startRecord = async () => {
  if (recording.value) return
  recorder = new AudioRecorder() as unknown as RecorderLike
  try {
    recording.value = true
    await recorder.start()
  } catch {
    recording.value = false
    recorder = null
  }
}

const stopRecord = async () => {
  if (!recorder) return
  try {
    await recorder.stop()
    const blob = recorder.getWAVBlob()
    await handleAudioToText(blob)
    draft.value = audioText.value || draft.value
    if (!expanded.value) toggleExpanded(true)
  } catch {
    Message.error(t('widget.routeFailed'))
  } finally {
    recording.value = false
    recorder = null
  }
}

const cancelRecord = async () => {
  if (!recorder) return
  try {
    await recorder.stop()
  } catch {
    /* 丢弃 */
  } finally {
    recording.value = false
    recorder = null
  }
}

const loadRecent = async () => {
  if (!loggedIn.value) {
    recent.value = []
    return
  }
  try {
    const response = await getRecentConversations(5)
    recent.value = (response.data || []) as SessionItem[]
  } catch {
    recent.value = []
  }
}

const loadPending = async () => {
  if (!loggedIn.value) {
    pendingCount.value = 0
    return
  }
  try {
    const response = await getToolConfirmations({ status: 'pending', page_size: 1 })
    pendingCount.value = Number((response.data as { total?: number } | undefined)?.total || 0)
  } catch {
    pendingCount.value = 0
  }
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

onMounted(() => {
  document.documentElement.classList.add('widget-mode')
  document.body.classList.add('widget-mode')
  void bootstrap()
  void loadRecent()
  void loadPending()
  pollTimer = window.setInterval(loadPending, 30_000)
  offMode = bridge?.onAppModeChanged?.((payload) => {
    if (payload.mode === 'widget') {
      void loadRecent()
      void loadPending()
    }
  }) || null
  offReplay = bridge?.onReplayTutorial?.(() => {
    choosing.value = false
    tutorialStep.value = 1
  }) || null
})

onUnmounted(() => {
  document.documentElement.classList.remove('widget-mode')
  document.body.classList.remove('widget-mode')
  if (pollTimer) window.clearInterval(pollTimer)
  offReplay?.()
  offMode?.()
  if (recorder) {
    try {
      void recorder.stop()
    } catch {
      /* 忽略 */
    }
    recorder = null
  }
})
</script>

<style scoped>
/* 组件窗口透明：只让胶囊与面板自身有背景 */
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
  align-items: stretch;
  color: var(--aicss-text);
  font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', sans-serif);
}

/* ---------- 胶囊 ---------- */
.wv-pill {
  flex: 0 0 auto;
  height: 54px;
  margin: 0 4px;
  padding: 0 8px 0 12px;
  border-radius: 999px;
  background: #1a1116;
  color: #f8e9f0;
  display: flex;
  align-items: center;
  gap: 8px;
  box-shadow: 0 12px 30px rgba(0, 0, 0, 0.3);
  user-select: none;
}
.wv-pill.is-coaching {
  box-shadow:
    0 0 0 2px var(--aicss-accent),
    0 0 28px color-mix(in srgb, var(--aicss-accent) 55%, transparent),
    0 12px 30px rgba(0, 0, 0, 0.3);
}
.wv-dot {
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
.wv-ph {
  flex: 1;
  min-width: 0;
  text-align: left;
  border: 0;
  background: transparent;
  color: rgba(255, 255, 255, 0.62);
  font: inherit;
  font-size: 12.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  cursor: text;
}
.wv-input {
  flex: 1;
  min-width: 0;
  height: 34px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(255, 255, 255, 0.08);
  color: #fff;
  padding: 0 12px;
  font: inherit;
  font-size: 12.5px;
  outline: none;
}
.wv-input::placeholder {
  color: rgba(255, 255, 255, 0.45);
}
.wv-mic,
.wv-chev {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  border: 0;
  background: rgba(255, 255, 255, 0.1);
  color: #fff;
  display: grid;
  place-items: center;
  cursor: pointer;
  flex: 0 0 auto;
}
.wv-mic svg,
.wv-chev svg {
  width: 15px;
  height: 15px;
}
.wv-mic.is-rec {
  background: var(--aicss-danger);
  box-shadow: 0 0 0 6px color-mix(in srgb, var(--aicss-danger) 30%, transparent);
}
.wv-chev svg {
  transition: transform 0.18s ease;
}
.wv-chev.is-up svg {
  transform: rotate(180deg);
}
.wv-bell {
  position: relative;
  width: 28px;
  height: 28px;
  border-radius: 50%;
  border: 0;
  background: transparent;
  color: rgba(255, 255, 255, 0.7);
  display: grid;
  place-items: center;
  cursor: pointer;
  flex: 0 0 auto;
}
.wv-bell svg {
  width: 16px;
  height: 16px;
}
.wv-badge {
  position: absolute;
  top: -2px;
  right: -4px;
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
.wv-avatar {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  border: 0;
  background: linear-gradient(135deg, var(--aicss-accent), color-mix(in srgb, var(--aicss-accent) 55%, var(--color-white)));
  color: #fff;
  font: inherit;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  flex: 0 0 auto;
}

/* ---------- 面板 ---------- */
.wv-panel {
  flex: 1;
  min-height: 0;
  margin: 8px 4px 0;
  border-radius: 20px;
  background: var(--aicss-surface);
  border: 1px solid var(--aicss-border);
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.28);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.wv-login {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 24px 20px;
  text-align: center;
}
.wv-login-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 800;
  color: var(--aicss-text);
}
.wv-login-desc {
  margin: 0 0 6px;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--aicss-muted);
}
.wv-section {
  padding: 12px 12px 4px;
  overflow-y: auto;
  flex: 1;
  min-height: 0;
}
.wv-section-title {
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.04em;
  color: var(--aicss-subtle);
  text-transform: uppercase;
  margin: 2px 2px 6px;
}
.wv-row {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 9px 8px;
  border: 0;
  border-radius: 12px;
  background: transparent;
  text-align: left;
  cursor: pointer;
}
.wv-row:hover {
  background: var(--aicss-surface-2);
}
.wv-row-ic {
  width: 26px;
  height: 26px;
  border-radius: 9px;
  background: var(--aicss-accent-soft);
  flex: 0 0 auto;
}
.wv-row-ic.is-device {
  background: color-mix(in srgb, var(--aicss-warning) 16%, transparent);
}
.wv-row-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.wv-row-name {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--aicss-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wv-row-meta {
  font-size: 10.5px;
  color: var(--aicss-subtle);
}
.wv-badge-run {
  font-size: 9.5px;
  font-weight: 700;
  color: #2d6bff;
  background: rgba(45, 107, 255, 0.1);
  padding: 2px 7px;
  border-radius: 999px;
}
.wv-badge-done {
  font-size: 9.5px;
  font-weight: 700;
  color: #0e9f6e;
  background: rgba(14, 159, 110, 0.12);
  padding: 2px 7px;
  border-radius: 999px;
}
.wv-empty {
  margin: 12px 0;
  text-align: center;
  font-size: 11.5px;
  color: var(--aicss-muted);
}
.wv-quick {
  display: flex;
  gap: 8px;
  padding: 0 12px 10px;
}
.wv-qbtn {
  flex: 1;
  height: 38px;
  border-radius: 11px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  color: var(--aicss-text-2);
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.wv-qbtn.primary {
  background: var(--aicss-accent);
  border-color: var(--aicss-accent);
  color: var(--color-white);
}
.wv-foot {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 12px;
  border-top: 1px solid var(--aicss-border);
  font-size: 10.5px;
  color: var(--aicss-subtle);
}
.wv-hint {
  flex: 1;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wv-full-link {
  border: 0;
  background: transparent;
  color: var(--aicss-accent-text);
  font: inherit;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
  flex: 0 0 auto;
}

/* ---------- 首次选择 / 教程 ---------- */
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
.wv-coach.step-1,
.wv-coach.step-2 {
  margin-top: 420px;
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
