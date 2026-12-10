<template>
  <!--
    背景填充不透明度（「我的→外观」滑条）：注入 CSS 变量 --wv-bg-fill（0–1）。

    **只调背景层的 alpha**，不碰文字/图标/边框/内高光：
    - 1 = 完整主题底色；0 = 背景填充消失，只剩毛玻璃模糊 + 边框 + 内高光，
      即"一块纯玻璃"，内容依然清晰可读；
    - 早期实现误用根容器 CSS opacity，会把整个组件（含文字）一起虚化——已废弃。

    同时作用于收起态胶囊与展开态面板（用户要的是组件整体观感一致）。
  -->
  <div
    class="wv-root"
    :class="{ 'is-expanded': expanded }"
    :style="{ '--wv-bg-fill': String(backgroundFill) }"
  >
    <!-- 头部：收起=胶囊（任务状态栏 + 语音），展开=面板顶栏（主题色，切换零跳变） -->
    <div class="wv-head" style="-webkit-app-region: drag">
      <!-- 账号头像：收起态悬停浮出账号卡（窗口由主进程临时加高，鼠标事件必须出 drag 区） -->
      <div
        class="wv-avatar"
        style="-webkit-app-region: no-drag"
        @mouseenter="openProfilePeek"
        @mouseleave="closeProfilePeek"
      >
        <button
          type="button"
          class="wv-brand"
          :aria-label="displayName"
          :title="displayName"
          @click="openMine"
        >
          <img v-if="avatarUrl" :src="avatarUrl" alt="" class="wv-brand-img" />
          <span v-else>{{ avatarText }}</span>
        </button>

        <Transition name="wv-peek">
          <div v-if="profilePeekOpen && !expanded" class="wv-profile" role="status">
            <div class="wv-profile-head">
              <span class="wv-profile-ava">
                <img v-if="avatarUrl" :src="avatarUrl" alt="" />
                <template v-else>{{ avatarText }}</template>
              </span>
              <span class="wv-profile-main">
                <span class="wv-profile-name">{{ displayName }}</span>
                <span class="wv-profile-plan">{{ membershipLabel }}</span>
              </span>
            </div>
            <div class="wv-profile-row">
              <span class="wv-profile-label">{{ t('widget.profile.credits') }}</span>
              <span class="wv-profile-value">{{ creditsValue }}</span>
            </div>
          </div>
        </Transition>
      </div>

      <!-- 收起态：任务状态 / 语音模式选择 / 录音中 -->
      <div
        v-if="!expanded"
        class="wv-capsule"
        style="-webkit-app-region: no-drag"
        @mouseenter="openStatusPeek"
        @mouseleave="onCapsuleLeave"
      >
        <Transition name="wv-swap" mode="out-in">
          <div
            v-if="capsuleRecording"
            key="recording"
            class="wv-capsule-recording"
            @click="stopCapsuleRecord()"
          >
            <span class="wv-rec-dot" />
            <span class="wv-rec-text">{{ t('widget.capsule.listening') }}</span>
            <span class="wv-rec-hint">{{ t('widget.capsule.tapToStop') }}</span>
          </div>

          <div v-else-if="capsuleTranscribing" key="transcribing" class="wv-capsule-recording">
            <span class="wv-rec-dot is-busy" />
            <span class="wv-rec-text">{{ t('widget.capsule.transcribing') }}</span>
          </div>

          <!-- 任务状态栏：不展开也能看到当前进行中的任务（点击展开详情） -->
          <button
            v-else
            key="status"
            type="button"
            class="wv-capsule-status"
            :title="capsuleStatusTitle"
            @click="toggleExpanded(true)"
          >
            <span
              class="wv-status-dot"
              :class="liveActive ? 'is-live' : runningConversationCount ? 'is-busy' : 'is-idle'"
            />
            <span class="wv-status-text">{{ capsuleStatusText }}</span>
          </button>
        </Transition>

        <button
          v-if="!capsuleRecording && !capsuleTranscribing"
          type="button"
          class="wv-icon"
          :class="{ 'is-on': voiceMenuOpen }"
          :title="t('widget.capsule.voice')"
          @click.stop="toggleVoiceMenu"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <rect x="9" y="3" width="6" height="11" rx="3" />
            <path d="M6 10.5v1a6 6 0 0 0 12 0v-1M12 17.5V21M8.5 21h7" />
          </svg>
        </button>

        <!-- 悬停展开：各会话当前在跑什么（窗口由主进程临时加高，见 setWidgetStatusPeek）。
             放在胶囊（no-drag）内：drag 区会吞掉鼠标事件，悬停必须绑在可交互容器上。 -->
        <Transition name="wv-peek">
          <div v-if="peekOpen && capsuleSessions.length" class="wv-peek">
            <button
              v-for="session in capsuleSessions.slice(0, STATUS_PEEK_MAX_ROWS)"
              :key="session.conversation_id"
              type="button"
              class="wv-peek-row"
              @click="openSessionFromPeek(session)"
            >
              <span
                class="wv-peek-dot"
                :class="RUNNING_STATUS_CLASS[session.status] || 'is-busy'"
              />
              <span class="wv-peek-main">
                <span class="wv-peek-title">{{ sessionDisplayTitle(session.title) }}</span>
                <span class="wv-peek-task">{{ session.task }}</span>
              </span>
              <span class="wv-peek-status">{{ statusLabelOf(session.status) }}</span>
            </button>
          </div>
        </Transition>
      </div>


      <!-- 展开态：标题 + 状态 -->
      <div v-else class="wv-who">
        <span class="wv-title">小钰</span>
        <span class="wv-sub-line">
          <span class="wv-status-dot" :class="statusDotClass" />
          <span class="wv-sub">{{ statusText }}</span>
        </span>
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
          v-if="loggedIn"
          type="button"
          class="wv-icon wv-bell"
          :class="{ 'has-badge': pendingCount > 0 }"
          :title="t('widget.approvals.pending')"
          @click="openApprovals"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M18 8a6 6 0 1 0-12 0c0 5-2 6.5-2 6.5h16S18 13 18 8Z" />
            <path d="M10.3 18a2 2 0 0 0 3.4 0" />
          </svg>
          <span v-if="pendingCount > 0" class="wv-badge">{{ pendingCount > 99 ? '99+' : pendingCount }}</span>
        </button>
        <!-- 置顶铆钉（收起态并入头部操作区；展开态在窗口右下角） -->
        <button
          v-if="!expanded"
          type="button"
          class="wv-icon wv-pin-mini"
          :class="{ 'is-on': pinned }"
          :title="pinned ? t('widget.pinOn') : t('widget.pinOff')"
          :aria-label="pinned ? t('widget.pinOn') : t('widget.pinOff')"
          :aria-pressed="pinned"
          @click="togglePinned"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M12 17v5" />
            <path d="M9 10.8a2 2 0 0 1-1.1 1.8l-1.8.9A2 2 0 0 0 5 15.2V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.8a2 2 0 0 0-1.1-1.8l-1.8-.9A2 2 0 0 1 15 10.8V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z" />
          </svg>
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

      <!-- 语音模式：从麦克风向下方左右弹出两个胶囊（相对 head 定位，不覆盖状态栏） -->
      <Transition name="wv-peek">
        <div
          v-if="voiceMenuOpen && !expanded"
          class="wv-voice-pop"
          style="-webkit-app-region: no-drag"
          role="menu"
        >
          <button type="button" class="wv-voice-pill" role="menuitem" @click="startCapsuleRecord">
            <span class="wv-voice-pill-icon">✎</span>
            <span class="wv-voice-pill-text">{{ t('widget.capsule.transcribe') }}</span>
          </button>
          <button type="button" class="wv-voice-pill" role="menuitem" @click="startLiveVoice">
            <span class="wv-voice-pill-icon">≈</span>
            <span class="wv-voice-pill-text">{{ t('widget.capsule.live') }}</span>
          </button>
        </div>
      </Transition>
    </div>

    <!-- 置顶铆钉（展开态窗口右下角）：默认选中 = 始终显示在其他窗口上方；
         取消后允许被其他窗口覆盖。任何页签都可切换，状态由主进程持久化。 -->
    <button
      v-if="expanded"
      type="button"
      class="wv-pin"
      :class="{ 'is-on': pinned }"
      :title="pinned ? t('widget.pinOn') : t('widget.pinOff')"
      :aria-label="pinned ? t('widget.pinOn') : t('widget.pinOff')"
      :aria-pressed="pinned"
      @click="togglePinned"
    >
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M12 17v5" />
        <path d="M9 10.8a2 2 0 0 1-1.1 1.8l-1.8.9A2 2 0 0 0 5 15.2V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.8a2 2 0 0 0-1.1-1.8l-1.8-.9A2 2 0 0 1 15 10.8V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z" />
      </svg>
    </button>

    <!-- 实时语音：v-if 控制连接生命周期（结束即销毁断开），v-show 让收起态保持采集；
         胶囊在收起态显示「实时对话中」，点胶囊可展开结束。 -->
    <div v-if="liveActive" v-show="expanded" class="wv-live">
      <div class="wv-live-head">
        <span class="wv-live-title">{{ t('widget.capsule.liveTitle') }}</span>
        <button type="button" class="wv-live-close" @click="closeLive">
          {{ t('widget.capsule.liveClose') }}
        </button>
      </div>
      <RealtimeVoiceDock :active="liveActive" @update:active="closeLive" @error="onLiveError" />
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
            @sent="onChatSent"
            @conversation="onChatSent"
            @live-voice="startLiveVoice"
          />
          <WidgetSessionsView ref="sessionsView"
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
            :opacity-adjustable="isDesktopAppModeAvailable()"
            :panel-opacity="backgroundFill"
            @replay="startTutorial"
            @full-panel="openFull"
            @devices="openDevices"
            @logged-out="onLoggedOut"
            @opacity-change="setBackgroundFill"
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
        <button type="button" class="wv-option is-on" @click="chooseWidget()">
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
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'

import { useAudioToText } from '@/shared/hooks/use-audio'
import { createAdaptivePolling } from '@/shared/hooks/use-adaptive-polling'
import { subscribeRealtimeSignal } from '@/shared/services/realtime-signal'
import { createAudioRecorder } from '@/shared/utils/audio-recorder'
import type { AudioRecorderLike } from '@/shared/utils/audio-recorder'
import RealtimeVoiceDock from '@/user/components/RealtimeVoiceDock.vue'

import { getToolConfirmations } from '@/shared/services/tool-confirmation'
import { listAccountRunningTasks } from '@/shared/services/running-tasks'
import type { AccountRunningSession } from '@/shared/services/running-tasks'
import { AUTH_REQUIRED_EVENT } from '@/shared/utils/request'
import { getStoredCredential } from '@/shared/utils/auth'
import { getDesktopAppModeBridge, isDesktopAppModeAvailable } from '@/shared/utils/desktop-app-mode'
import { displayConversationName } from '@/shared/utils/conversation-display'
import WidgetChatView from './views/WidgetChatView.vue'
import WidgetSessionsView from './views/WidgetSessionsView.vue'
import WidgetApprovalsView from './views/WidgetApprovalsView.vue'
import WidgetMineView from './views/WidgetMineView.vue'
import {
  readLastWidgetConversation,
  rememberWidgetConversation,
} from './widget-session-memory'
import WidgetDevicesView from './views/WidgetDevicesView.vue'
import WidgetLoginView from './views/WidgetLoginView.vue'
import { useWidgetProfile } from './use-widget-profile'

type TabKey = 'chat' | 'sessions' | 'approvals' | 'mine'

const { t } = useI18n()
const bridge = getDesktopAppModeBridge()

const expanded = ref(false)
// 置顶铆钉：默认选中（与主进程 app-mode.json 的缺省一致）；主进程是唯一权威
const pinned = ref(true)
/**
 * 背景填充不透明度（1=完整主题底色，0=纯毛玻璃）。主进程落盘、唯一权威。
 * 只作用于背景层 alpha（见模板注释），文字与边框不受影响。
 */
const backgroundFill = ref(1)
const loggedIn = ref(Boolean(getStoredCredential()))
const activeTab = ref<TabKey>('chat')
const mineView = ref<'root' | 'devices'>('root')

// 收起态胶囊：运行任务状态栏 / 语音模式选择 / 录音转写 / 实时语音入口
const voiceMenuOpen = ref(false)
const capsuleRecording = ref(false)
const capsuleTranscribing = ref(false)
const liveActive = ref(false)
const { text: capsuleAudioText, handleAudioToText } = useAudioToText()
let capsuleRecorder: AudioRecorderLike | null = null

// 任务状态栏：收起态每 5s 拉**账号级**运行任务（跨会话），单会话显示任务、
// 多会话显示数量；悬停临时加高窗口展示各会话列表。展开后由面板内任务卡接管，
// 停止轮询。轮询失败保留上次结果。
// 收起态状态栏要 5s 级新鲜度；展开态只为头部状态点服务，15s 足够，
// 快速切页时不会每个视图都在高频拉 running-tasks。
const RUNNING_TASK_POLL_COLLAPSED_MS = 5000
const RUNNING_TASK_POLL_EXPANDED_MS = 15000
const STATUS_PEEK_MAX_ROWS = 5
const capsuleSessions = ref<AccountRunningSession[]>([])
const peekOpen = ref(false)

// 账号卡（悬停头像）：用户名 + 会员 + 算力余额。收起态没有面板可放，
// 复用状态栏的「临时加高窗口」通道；数据在悬停时刷新（30s 节流）。
const profilePeekOpen = ref(false)
const {
  displayName,
  avatarUrl,
  avatarText,
  membershipLabel,
  creditsValue,
  loadProfile,
  reset: resetProfile,
} = useWidgetProfile(() => loggedIn.value)
// 任务胶囊走统一自适应轮询：服务端 state 变化会推送 running_tasks 信号唤醒，
// 未收到信号时按 5s（收起）/15s（展开）节奏，连续无变化退避到 60s 兜底。
// 页面隐藏自动暂停——组件窗口被遮挡时不再空转。
const taskPoller = createAdaptivePolling({
  run: () => pollCapsuleSessions(),
  activeMs: RUNNING_TASK_POLL_COLLAPSED_MS,
  idleMs: 60_000,
  idleAfter: 2,
})
// 待确认/审批数量：30s 起，无变化退避 60s，信号（approvals/tool_confirmation）即时唤醒
const pendingPoller = createAdaptivePolling({
  run: () => refreshPending(),
  activeMs: 30_000,
  idleMs: 60_000,
  idleAfter: 3,
})
let capsuleSignature = ''
let offRealtimeSignal: (() => void) | null = null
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
const sessionsView = ref<{ refresh?: () => void } | null>(null)
const chatView = ref<InstanceType<typeof WidgetChatView> | null>(null)

let offReplay: (() => void) | null = null
let offMode: (() => void) | null = null
let offNavigate: (() => void) | null = null
let offWake: (() => void) | null = null

const tabs: Array<{ key: TabKey; labelKey: string }> = [
  { key: 'chat', labelKey: 'widget.tabs.chat' },
  { key: 'sessions', labelKey: 'widget.tabs.sessions' },
  { key: 'approvals', labelKey: 'widget.tabs.approvals' },
  { key: 'mine', labelKey: 'widget.tabs.mine' },
]

/** 忙碌 = 有运行中任务或实时语音（与状态点颜色同源）。 */
const isBusy = computed(() => liveActive.value || capsuleSessions.value.length > 0)
const statusDotClass = computed(() => (isBusy.value ? 'is-busy' : 'is-idle'))
const statusText = computed(() => {
  if (!loggedIn.value) return t('widget.needLogin')
  if (tutorialStep.value) return t('widget.stepOf', { n: tutorialStep.value, total: 4 })
  return isBusy.value ? t('widget.status.busy') : t('widget.status.idle')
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
  closeVoiceMenu()
  closeStatusPeek()
  closeProfilePeek()
  if (!next) {
    // 收起只取消未完成的录音；实时语音是用户主动开启的模式，
    // 保留连接并在胶囊上显示状态（点胶囊可展开结束）。
    void cancelCapsuleRecord()
  }
  void bridge?.setWidgetExpanded?.(next)
}

/** 点头像：展开面板并进入「我的」（与铃铛→审批 同语义）。 */
const openMine = () => {
  if (!expanded.value) toggleExpanded(true)
  switchTab('mine')
}

/** 收起态点铃铛：先展开面板再切审批（角标在任何形态都可见）。 */
const openApprovals = () => {
  if (!expanded.value) toggleExpanded(true)
  switchTab('approvals')
}

/**
 * 置顶铆钉：默认选中 = 始终显示在最上层；取消后允许被其他窗口覆盖。
 * 主进程落定后回写（窗口层级只有主进程能改）；桥接缺失时不做无效状态变更。
 */
const togglePinned = () => {
  const setPinned = bridge?.setWidgetPinned
  if (!setPinned) return
  const next = !pinned.value
  pinned.value = next
  void Promise.resolve(setPinned(next))
    .then((result) => {
      if (typeof result === 'boolean') pinned.value = result
    })
    .catch(() => {
      pinned.value = !next
    })
}

const statusLabelOf = (status: string) => {
  const key = `taskDock.status.${status}`
  const label = t(key)
  return label === key ? t('taskDock.status.running') : label
}

/**
 * 背景填充不透明度（「我的→外观」滑条）：0–1，1=完整底色，0=纯毛玻璃。
 *
 * 本地先行 + 主进程落定回写：拖动时立刻生效（不等 IPC 往返），
 * 主进程返回钳位后的值再校正。
 */
const setBackgroundFill = (value: number) => {
  const next = Math.min(1, Math.max(0, Math.round(value * 100) / 100))
  backgroundFill.value = next
  const apply = bridge?.setWidgetBackground
  if (!apply) return
  void Promise.resolve(apply(next))
    .then((result) => {
      if (typeof result === 'number') backgroundFill.value = result
    })
    .catch(() => {
      /* 主进程失败保留本地值：下次交互会再试 */
    })
}

/** 会话默认名/哨兵统一走全端归一（真实标题 > 首条消息 > 「新对话」）。 */
const sessionDisplayTitle = (title: string) => displayConversationName(title, t)

const RUNNING_STATUS_CLASS: Record<string, string> = {
  suspended: 'is-warn',
  stalled: 'is-warn',
  waiting_person: 'is-warn',
}

const runningConversationCount = computed(() => capsuleSessions.value.length)
const capsuleStatusText = computed(() => {
  if (!loggedIn.value) return t('widget.needLogin')
  if (liveActive.value) return t('widget.capsule.liveRunning')
  if (!capsuleSessions.value.length) return t('widget.capsule.idle')
  if (capsuleSessions.value.length === 1) {
    const session = capsuleSessions.value[0]
    return `${session.task} · ${statusLabelOf(session.status)}`
  }
  return t('widget.capsule.multiRunning', { count: capsuleSessions.value.length })
})
const capsuleStatusTitle = computed(() => {
  if (!loggedIn.value) return t('widget.needLogin')
  if (liveActive.value) return t('widget.capsule.liveRunningHint')
  if (!capsuleSessions.value.length) return t('widget.capsule.idleHint')
  if (capsuleSessions.value.length === 1) {
    const session = capsuleSessions.value[0]
    return `${sessionDisplayTitle(session.title)} · ${session.task}`
  }
  return t('widget.capsule.peekHint')
})

const peekHeight = ref(0)

/** 按浮层实际布局测量加高量：资料卡/任务列表/语音卡片内容不同，常量必然裁切。 */
const measurePeekHeight = () => {
  const nodes = Array.from(
    document.querySelectorAll<HTMLElement>('.wv-peek, .wv-voice-pop, .wv-profile'),
  )
  let bottom = 0
  for (const node of nodes) {
    if (!node.offsetParent) continue
    const rect = node.getBoundingClientRect()
    if (rect.height > 0) bottom = Math.max(bottom, rect.bottom)
  }
  return bottom > 54 ? Math.ceil(bottom - 54 + 10) : 0
}

/** 悬停浮层高度同步给主进程：窗口在收起态临时加高，收起后恢复胶囊高度。 */
const syncStatusPeek = async () => {
  await nextTick()
  peekHeight.value = measurePeekHeight()
  void bridge?.setWidgetStatusPeek?.(peekHeight.value)
}

const openStatusPeek = () => {
  if (expanded.value || voiceMenuOpen.value || !capsuleSessions.value.length) return
  peekOpen.value = true
  void syncStatusPeek()
}

const closeStatusPeek = () => {
  if (!peekOpen.value) return
  peekOpen.value = false
  void syncStatusPeek()
}

const handleVoiceOutside = (event: Event) => {
  const target = event.target as HTMLElement | null
  if (target?.closest('.wv-capsule, .wv-voice-pop')) return
  closeVoiceMenu()
}

const handleVoiceEscape = (event: KeyboardEvent) => {
  if (event.key === 'Escape') closeVoiceMenu()
}

const openVoiceMenu = () => {
  if (expanded.value) return
  peekOpen.value = false
  voiceMenuOpen.value = true
  void syncStatusPeek()
  document.addEventListener('pointerdown', handleVoiceOutside, true)
  document.addEventListener('keydown', handleVoiceEscape)
}

const closeVoiceMenu = () => {
  document.removeEventListener('pointerdown', handleVoiceOutside, true)
  document.removeEventListener('keydown', handleVoiceEscape)
  if (!voiceMenuOpen.value) return
  voiceMenuOpen.value = false
  void syncStatusPeek()
}

const toggleVoiceMenu = () => {
  if (voiceMenuOpen.value) closeVoiceMenu()
  else openVoiceMenu()
}

/** 鼠标离开胶囊（含下方弹层）：收起任务列表与语音菜单。 */
const onCapsuleLeave = () => {
  // 任务列表是 hover 交互，离开即收；语音菜单是 click 交互，只在
  // 选中/点击外部/Esc 时关闭（hover 生命周期会被间隙、窗口加高抖动打断）。
  closeStatusPeek()
}

const openProfilePeek = () => {
  if (expanded.value || !loggedIn.value) return
  profilePeekOpen.value = true
  void loadProfile()
  void syncStatusPeek()
}

const closeProfilePeek = () => {
  if (!profilePeekOpen.value) return
  profilePeekOpen.value = false
  void syncStatusPeek()
}


const pollCapsuleSessions = async (): Promise<boolean> => {
  // 展开态也需要（头部状态点/忙碌文案），只按登录态启停
  if (!loggedIn.value) {
    const changed = capsuleSessions.value.length > 0 || capsuleSignature !== ''
    capsuleSessions.value = []
    capsuleSignature = ''
    return changed
  }
  try {
    const resp = await listAccountRunningTasks()
    const next = resp.data?.sessions || []
    // 返回「是否有变化」供自适应轮询退避；无变化时逐步拉长到 60s 兜底
    const signature = JSON.stringify(next)
    const changed = signature !== capsuleSignature
    capsuleSignature = signature
    capsuleSessions.value = next
    if (peekOpen.value) void syncStatusPeek()
    return changed
  } catch {
    /* 拉取失败保留上次结果，不打扰用户；按无变化退避，避免故障时打爆接口 */
    return false
  }
}

const restartTaskPolling = () => {
  taskPoller.stop()
  capsuleSignature = ''
  if (!loggedIn.value) {
    capsuleSessions.value = []
    closeStatusPeek()
    return
  }
  taskPoller.setActiveMs(
    expanded.value ? RUNNING_TASK_POLL_EXPANDED_MS : RUNNING_TASK_POLL_COLLAPSED_MS,
  )
  taskPoller.start()
}

watch([() => expanded.value, loggedIn], restartTaskPolling)
// 登录态到位后立即补一次待确认数（bootstrap 可能晚于 poller 首轮，首轮会以未登录跳过）
watch(loggedIn, (value) => {
  if (value) pendingPoller.wake()
})

// 会话视图是 v-if 懒挂载：首次进入 / 再次切回都要拉一次，否则刚发的会话看不到。
watch(activeTab, (tab) => {
  if (tab !== 'sessions') return
  void nextTick().then(() => {
    const sessions = sessionsView.value as { refresh?: () => void } | null
    sessions?.refresh?.()
  })
})

/** 点悬停列表里的会话：展开并切到该会话，继续看进度。 */
const openSessionFromPeek = async (session: AccountRunningSession) => {
  const target = String(session.conversation_id || '').trim()
  if (!target) {
    // 没有会话 id 说明任务还在「会话解析之前」：给一次即时刷新再放弃，避免点了没反应。
    void pollCapsuleSessions()
    return
  }
  closeStatusPeek()
  toggleExpanded(true)
  await nextTick()
  switchTab('chat')
  await chatView.value?.openConversation(target)
  currentConversationId.value = target
  rememberWidgetConversation(target)
}

/** 语音转写结果直接交给对话发送（收起态没有输入框可回填）。 */
const sendCapsuleText = async (text: string) => {
  const value = text.trim()
  if (!value) return
  if (!loggedIn.value) {
    toggleExpanded(true)
    return
  }
  if (!expanded.value) toggleExpanded(true)
  await nextTick()
  await chatView.value?.sendText(value)
}

const startCapsuleRecord = async () => {
  if (!loggedIn.value) {
    toggleExpanded(true)
    return
  }
  closeVoiceMenu()
  const recorder = createAudioRecorder()
  try {
    await recorder.start()
    capsuleRecorder = recorder
    capsuleRecording.value = true
  } catch {
    Message.error(t('widget.capsule.micFailed'))
  }
}

/** 结束录音并转写：成功后直接交给对话发送（与移动端「说完即发」一致）。 */
const stopCapsuleRecord = async (send = true) => {
  const recorder = capsuleRecorder
  if (!recorder) return
  capsuleRecorder = null
  capsuleRecording.value = false
  capsuleTranscribing.value = true
  try {
    await recorder.stop()
    await handleAudioToText(recorder.getWAVBlob())
    const text = capsuleAudioText.value.trim()
    if (text && send) {
      await sendCapsuleText(text)
    }
  } catch {
    Message.error(t('widget.capsule.transcribeFailed'))
  } finally {
    capsuleTranscribing.value = false
  }
}

/** 收起时取消：只停录音，不转写不发送。 */
const cancelCapsuleRecord = async () => {
  const recorder = capsuleRecorder
  capsuleRecorder = null
  capsuleRecording.value = false
  capsuleTranscribing.value = false
  if (!recorder) return
  try {
    await recorder.stop()
  } catch {
    /* 停止失败忽略：麦克风随窗口释放 */
  }
}

const startLiveVoice = () => {
  if (!loggedIn.value) {
    toggleExpanded(true)
    return
  }
  closeVoiceMenu()
  liveActive.value = true
  // 不强制展开：收起态也运行实时语音，胶囊显示「实时对话中」，点一下再展开看详情。
}

const closeLive = () => {
  liveActive.value = false
}

const onLiveError = () => {
  // 保留面板：dock 内部显示错误态并允许重试，不把用户直接弹回对话。
  Message.error(t('widget.capsule.liveFailed'))
}

const switchTab = (key: TabKey) => {
  activeTab.value = key
  visited.value[key] = true
  // 切回「我的」时回到根视图，不停在上次的设备子页。
  mineView.value = 'root'
}

const onChatSent = (conversationId: string) => {
  currentConversationId.value = conversationId
  // 新会话建好后立刻记住：应用重启/渲染进程重载后能直接回到这个会话
  rememberWidgetConversation(conversationId)
  // 新会话/新消息发出后**立刻**刷新运行任务与会话列表：
  // - 状态栏「工作中」原依赖轮询（收起 5s / 展开 15s），实测用户等 10 秒才看到；
  // - 会话列表在懒挂载（v-if）时尚未存在，refresh 会落空，切过去时要再拉一次。
  void pollCapsuleSessions()
  const sessions = sessionsView.value as { refresh?: () => void } | null
  sessions?.refresh?.()
}

const openConversation = async (item: { id: string }) => {
  await chatView.value?.openConversation(item.id)
  currentConversationId.value = item.id
  rememberWidgetConversation(item.id)
  switchTab('chat')
}

const startNewChat = () => {
  chatView.value?.startNew()
  currentConversationId.value = ''
  // 用户主动新建 = 放弃上次那个会话，清掉记忆（否则下次打开又跳回去）
  rememberWidgetConversation('')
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
  voiceMenuOpen.value = false
  void refreshPending()
  void loadProfile(true)
}

/** 退出登录：留在组件并显示登录框（不跳完整面板）。 */
const onLoggedOut = () => {
  loggedIn.value = false
  activeTab.value = 'chat'
  voiceMenuOpen.value = false
  liveActive.value = false
  closeProfilePeek()
  // 账号卡数据随登录态清空：避免换号后仍显示上一个账号的会员/算力
  resetProfile()
  void cancelCapsuleRecord()
}

const openInFull = (target: string | { path: string; query?: Record<string, string> }) => {
  void bridge?.openInFullPanel?.(target)
}

const refreshPending = async (): Promise<boolean> => {
  if (!loggedIn.value) {
    const changed = pendingCount.value !== 0
    pendingCount.value = 0
    return changed
  }
  try {
    const resp = await getToolConfirmations({ status: 'pending', page_size: 1 })
    const next = Number((resp as { total?: number }).total || 0)
    const changed = next !== pendingCount.value
    pendingCount.value = next
    return changed
  } catch {
    pendingCount.value = 0
    return false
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
  // 置顶状态以主进程为准（缺省视为选中，与「默认置顶」一致）
  pinned.value = state.pinned !== false
  // 面板透明度同理：主进程落盘值，缺省 1（不透明）
  if (typeof state.background === 'number') backgroundFill.value = state.background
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
  pendingPoller.start()
  // 服务端状态变化 → 立即刷新对应数据；轮询只作兜底。
  offRealtimeSignal = subscribeRealtimeSignal(({ signal, payload }) => {
    if (signal === 'running_tasks') {
      taskPoller.wake()
      // conversation_linked：任务刚绑定会话，会话列表可能刚出现，立即刷新
      if (payload?.conversation_id) sessionsView.value?.refresh?.()
      return
    }
    if (signal === 'conversations') {
      taskPoller.wake()
      sessionsView.value?.refresh?.()
      return
    }
    if (signal === 'approvals' || signal === 'tool_confirmation') {
      pendingPoller.wake()
    }
  })
  restartTaskPolling()
  void loadProfile()
  offMode = bridge?.onAppModeChanged?.((payload) => {
    // 置顶状态与形态无关：主进程落定后同步铆钉（托盘/其它窗口改也一致）
    pinned.value = payload.pinned !== false
    if (typeof payload.background === 'number') backgroundFill.value = payload.background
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
  // 「小钰小钰」唤醒 → 展开面板 + 切到对话 + 启动实时语音（与手机语音助手一致）。
  // 未登录时不启动语音，只展开到对话页引导登录。
  offWake = bridge?.onWake?.(() => {
    if (!loggedIn.value) {
      toggleExpanded(true)
      activeTab.value = 'chat'
      Message.info(t('desktopDevice.wakeLoginRequired'))
      return
    }
    toggleExpanded(true)
    activeTab.value = 'chat'
    startLiveVoice()
  }) || null

  // 恢复上次打开的会话（2026-12-03）：应用重启 / 渲染进程重载后，
  // 组件不该回到空白对话——用户上次正在看的会话直接接上，进度也会随之
  // 由 use-widget-chat.resumeActiveRun 接管。
  //
  // 时机：挂载时登录态可能还没就绪（bootstrap 异步），所以这里**不判断一次**，
  // 而是交给下面的 watch(loggedIn) 在登录态到位后恢复；已登录则立即恢复。
  restoreLastConversation()
})

/**
 * 恢复上次会话（只做一次）。
 *
 * 用 `restoredLastConversation` 而不是「每次都恢复」：用户在本进程内主动
 * 新建/切换会话后，不该被重复拉回旧会话。
 */
let restoredLastConversation = false
const restoreLastConversation = () => {
  if (restoredLastConversation) return
  const lastConversation = readLastWidgetConversation()
  if (!lastConversation || !loggedIn.value) return
  restoredLastConversation = true
  void nextTick().then(async () => {
    switchTab('chat')
    await chatView.value?.openConversation(lastConversation)
    currentConversationId.value = lastConversation
  })
}

// 登录态就绪（bootstrap 完成 / 用户就地登录成功）后补一次恢复
watch(loggedIn, (value) => {
  if (value) restoreLastConversation()
})

onUnmounted(() => {
  window.removeEventListener(AUTH_REQUIRED_EVENT, onAuthRequired)
  document.documentElement.classList.remove('widget-mode')
  document.body.classList.remove('widget-mode')
  taskPoller.stop()
  pendingPoller.stop()
  offRealtimeSignal?.()
  offRealtimeSignal = null
  closeVoiceMenu()
  void cancelCapsuleRecord()
  offReplay?.()
  offMode?.()
  offNavigate?.()
  offWake?.()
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

/* Arco 弹层（执行位置 / 退出确认等）的根容器铺满窗口矩形，遮罩会在组件圆角外
   露出直角黑框；裁成与展开态面板一致的圆角（收起态 54px 高时自动等比缩成胶囊） */
:global(html.widget-mode .arco-modal-container) {
  border-radius: 32px;
  overflow: hidden;
}

.wv-root {
  height: 100vh;
  position: relative;
  display: flex;
  flex-direction: column;
  color: var(--aicss-text);
  font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', sans-serif);
  /* 收起态 = 窗口全高的胶囊（半径直接取半高），与窗口形状保持同一条弧线；
     展开态面板再用 32px 圆角。 */
  border-radius: 999px;
  overflow: hidden;
  /*
    毛玻璃底：半透明主题底色 + backdrop 模糊。
    `--wv-bg-fill`（0–1，由「我的→外观」滑条注入）只缩放**背景层 alpha**：
      1 → 92% / 82%（原观感）；0 → 完全透明（背景填充消失）。
    用 calc 乘 fill，保证 0 时 alpha 精确归零；文字/图标/边框/内高光不参与。
  */
  background: linear-gradient(
    180deg,
    color-mix(in srgb, var(--aicss-surface) calc(92% * var(--wv-bg-fill, 1)), transparent),
    color-mix(in srgb, var(--aicss-surface) calc(82% * var(--wv-bg-fill, 1)), transparent)
  );
  backdrop-filter: blur(22px) saturate(1.6);
  -webkit-backdrop-filter: blur(22px) saturate(1.6);
  border: 1px solid color-mix(in srgb, var(--aicss-border-strong) 72%, transparent);
  /* 玻璃厚度：顶部高光 + 底部内暗影 + 1px 内亮边。
     外投影会被同尺寸窗口裁掉，立体感只能靠内影与高光（有留白时见 .is-peek）。
     **这些属于"玻璃本身"，不随背景填充浓淡消失**——background 拉到 0 时
     正是靠它们维持边界与质感（用户描述的"只有边框阴影立体感高光"）。 */
  box-shadow:
    inset 0 1px 0 color-mix(in srgb, var(--color-white) 58%, transparent),
    inset 0 -12px 20px -14px rgba(0, 0, 0, 0.28),
    inset 0 0 0 1px color-mix(in srgb, var(--color-white) 16%, transparent);
}
.wv-root:not(.is-expanded) {
  height: 54px;
  overflow: visible;
  background: transparent;
  border: 0;
  box-shadow: none;
  backdrop-filter: none;
  -webkit-backdrop-filter: none;
}
/* 收起态胶囊：玻璃底 = 主题薄纱（accent 12%）+ 低 alpha 主题底渐变；
   立体感（边框/内高光/内暗影）保持原样，窗口加高时也不会变成整块黑边。
   注 1：纯色只能出现在 background 简写的**最后一层**——把 color-mix(...) 放在图层
   列表开头会让整条声明被丢弃（历史 bug：胶囊长期无玻璃底、纯透明，桌面直接透出）。
   注 2：透明窗口在 Windows 上采样不到窗口背后的桌面像素，backdrop-filter 无法真正
   模糊桌面（部分版本还会输出暗色矩形），观感由低 alpha 底色柔化呈现。
   两层都乘 `--wv-bg-fill`：滑条拉到 0 时背景填充完全消失，只剩边框+内高光
   （即用户要的"纯毛玻璃胶囊"）。 */
.wv-root:not(.is-expanded) .wv-head {
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--aicss-border-strong) 72%, transparent);
  background:
    /* 主题薄纱（纯色层用渐变表达，保证位于 surface 渐变之上、随主题变色） */
    linear-gradient(
      color-mix(in srgb, var(--aicss-accent) calc(12% * var(--wv-bg-fill, 1)), transparent),
      color-mix(in srgb, var(--aicss-accent) calc(12% * var(--wv-bg-fill, 1)), transparent)
    ),
    /* 玻璃底：上亮下暗的低 alpha 渐变，桌面内容压暗柔化后隐约透出 */
    linear-gradient(
      180deg,
      color-mix(in srgb, var(--aicss-surface) calc(84% * var(--wv-bg-fill, 1)), transparent),
      color-mix(in srgb, var(--aicss-surface) calc(64% * var(--wv-bg-fill, 1)), transparent)
    );
  box-shadow:
    inset 0 1px 0 color-mix(in srgb, var(--color-white) 55%, transparent),
    inset 0 0 0 1px color-mix(in srgb, var(--color-white) 12%, transparent),
    inset 0 -10px 18px -14px rgba(0, 0, 0, 0.22);
}
.wv-root.is-expanded {
  border-radius: 32px;
  /* 展开态是内容面板：玻璃降到 94% 不透明，保证正文可读（同样受滑条缩放） */
  background: color-mix(
    in srgb,
    var(--aicss-surface) calc(94% * var(--wv-bg-fill, 1)),
    transparent
  );
}

/* 头部：主题色薄纱叠在玻璃底上（accent 12%），颜色随主题；收起/展开共用，切换零跳变。
   同样受 `--wv-bg-fill` 缩放，否则面板背景拉到 0 时头部仍是一块实心色带。 */
.wv-head {
  position: relative;
  flex: 0 0 auto;
  height: 54px;
  padding: 0 8px 0 12px;
  display: flex;
  align-items: center;
  gap: 9px;
  background: color-mix(
    in srgb,
    var(--aicss-accent) calc(12% * var(--wv-bg-fill, 1)),
    transparent
  );
  border-bottom: 1px solid transparent;
  user-select: none;
}
.is-expanded .wv-head {
  border-bottom-color: var(--aicss-border);
}
/* 收起态胶囊：输入条与语音模式选择（就地切换，不溢出 54px 窗口） */
.wv-capsule {
  position: relative;
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 4px;
}
/* 胶囊与浮层之间的 8px 间隙计入悬停范围：否则鼠标穿过去就触发 mouseleave，
   菜单/列表在选中前消失（语音弹层与任务列表都受影响）。 */
.wv-capsule::after {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  top: 100%;
  height: 10px;
}
.wv-capsule-status {
  flex: 1;
  min-width: 0;
  height: 34px;
  border-radius: 999px;
  border: 1px solid transparent;
  background: transparent;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 10px;
  cursor: pointer;
  font: inherit;
  text-align: left;
}
.wv-capsule-status:hover {
  background: color-mix(in srgb, var(--aicss-accent) 8%, transparent);
}
.wv-status-dot {
  flex: 0 0 auto;
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.wv-status-dot.is-idle {
  /* 空闲 = 绿色：一眼可办事 */
  background: var(--aicss-success);
}
.wv-status-dot.is-busy {
  /* 执行中 = 红色 + 脉冲：与空闲绿形成明确对照 */
  background: var(--aicss-danger);
  animation: wv-pulse 1.2s ease-in-out infinite;
}
.wv-status-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11.5px;
  color: var(--aicss-text-2);
}
.wv-capsule-recording {
  flex: 1;
  min-width: 0;
  height: 34px;
  border-radius: 999px;
  border: 1px solid var(--aicss-danger);
  background: color-mix(in srgb, var(--aicss-danger) 10%, color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent));
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 0 12px;
  cursor: pointer;
}
.wv-rec-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--aicss-danger);
  animation: wv-pulse 1s ease-in-out infinite;
}
.wv-rec-dot.is-busy {
  background: var(--aicss-warning);
  animation-duration: 1.3s;
}
.wv-rec-text {
  font-size: 11px;
  font-weight: 700;
  color: var(--aicss-text);
}
.wv-rec-hint {
  margin-left: auto;
  font-size: 9.5px;
  color: var(--aicss-muted);
}
@keyframes wv-pulse {
  0%,
  100% {
    opacity: 1;
    transform: scale(1);
  }
  50% {
    opacity: 0.45;
    transform: scale(0.82);
  }
}
/* 输入 ⇄ 语音菜单 ⇄ 录音 的切换动画 */
.wv-swap-enter-active,
.wv-swap-leave-active {
  transition: opacity 0.16s ease, transform 0.16s ease;
}
.wv-swap-enter-from {
  opacity: 0;
  transform: translateY(6px) scale(0.98);
}
.wv-swap-leave-to {
  opacity: 0;
  transform: translateY(-6px) scale(0.98);
}
/* 语音模式弹层：从麦克风向下方左右弹出两个胶囊（不占用状态栏） */
/* 两个独立小卡片从麦克风下方左右分开弹出：容器本身透明，不形成整块面板 */
.wv-voice-pop {
  position: absolute;
  top: calc(100% + 10px);
  right: 6px;
  z-index: 31;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  transform-origin: 82% 0;
}
.wv-voice-pill {
  flex: 0 0 auto;
  height: 40px;
  padding: 0 12px;
  border-radius: 14px;
  border: 1px solid color-mix(in srgb, var(--aicss-border-strong) 80%, transparent);
  /* 跟随主题：与胶囊同一层主题薄纱 + 表面色，不再用纯白 */
  background: color-mix(in srgb, var(--aicss-accent) 10%, color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent));
  box-shadow:
    inset 0 1px 0 color-mix(in srgb, var(--color-white) 55%, transparent),
    inset 0 -8px 14px -12px rgba(0, 0, 0, 0.18);
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  cursor: pointer;
  font: inherit;
  white-space: nowrap;
}
.wv-voice-pill:nth-child(1) {
  animation: wv-voice-in-left 0.16s ease-out both;
}
.wv-voice-pill:nth-child(2) {
  animation: wv-voice-in-right 0.16s ease-out both;
}
@keyframes wv-voice-in-left {
  from {
    opacity: 0;
    transform: translate(14px, -6px) scale(0.9);
  }
  to {
    opacity: 1;
    transform: translate(0, 0) scale(1);
  }
}
@keyframes wv-voice-in-right {
  from {
    opacity: 0;
    transform: translate(-14px, -6px) scale(0.9);
  }
  to {
    opacity: 1;
    transform: translate(0, 0) scale(1);
  }
}
.wv-voice-pill:hover {
  border-color: var(--aicss-accent);
  /* 温和的主题高亮：accent-soft 在部分主题里接近实心蓝，文字对比不足 */
  background: color-mix(in srgb, var(--aicss-accent) 16%, color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent));
}
.wv-voice-pill-icon {
  font-size: 13px;
  color: var(--aicss-accent-text);
}
.wv-voice-pill-text {
  font-size: 11.5px;
  font-weight: 700;
  color: var(--aicss-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wv-icon.is-on {
  background: color-mix(in srgb, var(--aicss-accent-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
  color: var(--aicss-accent-text);
}

/* 置顶铆钉（展开态窗口右下角）：选中 = 始终显示在最上层；取消后回归普通层级。
   收起态窗口只有 54px 高，同一功能并入头部操作区（.wv-pin-mini）。 */
.wv-pin {
  position: absolute;
  /* 展开态 32px 圆角：贴角 8px 会被 overflow:hidden 裁掉弧外部分（12px 起安全） */
  right: 12px;
  bottom: 12px;
  z-index: 9;
  width: 26px;
  height: 26px;
  padding: 0;
  border-radius: 50%;
  border: 1px solid color-mix(in srgb, var(--aicss-border-strong) 60%, transparent);
  background: color-mix(in srgb, var(--aicss-surface) 82%, transparent);
  color: var(--aicss-muted);
  display: grid;
  place-items: center;
  cursor: pointer;
  opacity: 0.72;
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  transition:
    opacity 0.15s ease,
    color 0.15s ease,
    background 0.15s ease,
    border-color 0.15s ease;
}
.wv-pin svg {
  width: 14px;
  height: 14px;
}
.wv-pin:hover {
  opacity: 1;
  color: var(--aicss-text);
  background: color-mix(in srgb, var(--aicss-accent) 10%, color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent));
}
.wv-pin.is-on {
  opacity: 1;
  color: var(--aicss-accent-text);
  border-color: color-mix(in srgb, var(--aicss-accent) 46%, transparent);
  background: color-mix(in srgb, var(--aicss-accent-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
}
.wv-status-dot.is-live {
  background: var(--aicss-danger);
  animation: wv-pulse 1.2s ease-in-out infinite;
}

/* 浮层（任务列表 / 资料卡 / 语音卡片）与胶囊完全分离：
   - 收起态容器固定 54px、透明、不画投影，胶囊始终由 .wv-head 单独绘制；
   - 浮层 absolute 溢出容器显示在窗口下方透明区域，尺寸/阴影互不影响。 */
.wv-peek {
  position: absolute;
  top: calc(100% + 8px);
  left: 10px;
  right: 10px;
  z-index: 30;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px;
  max-height: 234px;
  overflow-y: auto;
  border-radius: 16px;
  border: 1px solid color-mix(in srgb, var(--aicss-border-strong) 80%, transparent);
  background: color-mix(in srgb, var(--aicss-surface) 97%, transparent);
  box-shadow:
    inset 0 1px 0 color-mix(in srgb, var(--color-white) 45%, transparent),
    inset 0 -10px 18px -16px rgba(0, 0, 0, 0.2);
}
.wv-peek-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-height: 42px;
  padding: 6px 8px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  cursor: pointer;
  font: inherit;
  text-align: left;
}
.wv-peek-row:hover {
  background: color-mix(in srgb, var(--aicss-accent-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
}
.wv-peek-dot {
  flex: 0 0 auto;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--aicss-accent);
  animation: wv-pulse 1.2s ease-in-out infinite;
}
.wv-peek-dot.is-warn {
  background: var(--aicss-warning);
}
.wv-peek-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.wv-peek-title {
  font-size: 11px;
  font-weight: 700;
  color: var(--aicss-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wv-peek-task {
  font-size: 10.5px;
  color: var(--aicss-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wv-peek-status {
  flex: 0 0 auto;
  font-size: 9.5px;
  font-weight: 600;
  color: var(--aicss-accent-text);
}
.wv-peek-enter-active,
.wv-peek-leave-active {
  transition: opacity 0.14s ease, transform 0.14s ease;
}
.wv-peek-enter-from,
.wv-peek-leave-to {
  opacity: 0;
  transform: translateY(-6px);
}
/* 实时语音面板（展开态顶部） */
.wv-live {
  flex: 0 0 auto;
  margin: 8px 12px 0;
  padding: 10px 12px 12px;
  border-radius: 16px;
  border: 1px solid var(--aicss-border-strong);
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
}
.wv-live-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}
.wv-live-title {
  font-size: 12px;
  font-weight: 800;
  color: var(--aicss-text);
}
.wv-live-close {
  border: 0;
  background: transparent;
  color: var(--aicss-danger);
  font: inherit;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
}
/* 账号头像：圆形（与胶囊/状态栏同一条弧线），悬停浮出账号卡 */
.wv-avatar {
  position: relative;
  flex: 0 0 auto;
  display: flex;
}
.wv-brand {
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  overflow: hidden;
  display: grid;
  place-items: center;
  background: linear-gradient(135deg, var(--aicss-accent), color-mix(in srgb, var(--aicss-accent) 55%, var(--color-white)));
  color: var(--color-white);
  font: inherit;
  font-size: 11.5px;
  font-weight: 800;
  cursor: pointer;
}
.wv-brand-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.wv-profile {
  position: absolute;
  /* 卡片顶在胶囊下沿之外并留 8px 间距（头像容器比胶囊矮，需补偿） */
  top: calc(100% + 21px);
  left: -6px;
  z-index: 40;
  width: 216px;
  padding: 10px;
  border-radius: 14px;
  border: 1px solid color-mix(in srgb, var(--aicss-border-strong) 80%, transparent);
  background: color-mix(in srgb, var(--aicss-surface) 97%, transparent);
  box-shadow:
    inset 0 1px 0 color-mix(in srgb, var(--color-white) 48%, transparent),
    inset 0 -10px 18px -16px rgba(0, 0, 0, 0.2);
}
/* 桥接头像与卡片之间的 8px 间隙：鼠标穿过去不算离开，避免卡片闪退 */
.wv-profile::before {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  top: -9px;
  height: 9px;
}
.wv-profile-head {
  display: flex;
  align-items: center;
  gap: 9px;
}
.wv-profile-ava {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  overflow: hidden;
  display: grid;
  place-items: center;
  background: color-mix(in srgb, var(--aicss-accent-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
  color: var(--aicss-accent-text);
  font-size: 12px;
  font-weight: 800;
  flex: 0 0 auto;
}
.wv-profile-ava img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.wv-profile-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.wv-profile-name {
  font-size: 12px;
  font-weight: 800;
  color: var(--aicss-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wv-profile-plan {
  font-size: 10.5px;
  color: var(--aicss-accent-text);
}
.wv-profile-row {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--aicss-border);
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.wv-profile-label {
  font-size: 10.5px;
  color: var(--aicss-muted);
}
.wv-profile-value {
  font-size: 12px;
  font-weight: 800;
  color: var(--aicss-text);
}
.wv-who {
  /* 相对整个头部视觉居中：左右按钮宽度不等，flex 居中会偏移 */
  position: absolute;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  align-items: center;
  text-align: center;
  pointer-events: none;
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.wv-sub-line {
  display: flex;
  align-items: center;
  gap: 6px;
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
  /* wv-who 绝对居中后不再占位，主动把操作区推到最右（收起态无影响） */
  margin-left: auto;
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
  background: color-mix(in srgb, var(--aicss-surface-2) calc(100% * var(--wv-bg-fill, 1)), transparent);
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
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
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
  /* absolute 而非 fixed：跟随 .wv-root 的圆角被裁剪；
     fixed 会铺满窗口矩形，在四角露出直角遮罩（2026-11-24 实测） */
  position: absolute;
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
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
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
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
  text-align: left;
  cursor: pointer;
}
.wv-option.is-on {
  border-color: var(--aicss-accent);
  background: color-mix(in srgb, var(--aicss-accent-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
}
.wv-option-ic {
  width: 36px;
  height: 36px;
  border-radius: 11px;
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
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
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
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

/* ---------------- 背景填充联动（--wv-bg-fill） ----------------
 *
 * 「我的→外观」把背景填充调低时，壳内控件（输入框、附件的实色底）
 * 若保持完全不透明，就会像一块块不透明色贴在一块玻璃上，观感杂乱
 * （2026-12-03 用户反馈：「有些按钮和输入框之类的没有处理干净」）。
 *
 * 这里统一让**容器类填充**跟随滑条；**语义色不跟随**——
 * accent（主按钮）、danger/warning/success（状态点、危险操作）保持原色，
 * 它们是"信号"不是"填充"，淡化会让用户分不清状态。
 *
 * ChatComposer 是共用组件（Web/移动/管理端都用），不在它内部改，
 * 而是由这里用 :deep 覆盖，避免污染其他端。
 */
:deep(.chat-composer__shell) {
  background: color-mix(
    in srgb,
    var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)),
    transparent
  );
}

/* 输入区的附件缩略图底也跟随（否则背景透明后它们变成一排实心块） */
:deep(.chat-composer__attachment) {
  background: color-mix(
    in srgb,
    var(--aicss-surface-2) calc(100% * var(--wv-bg-fill, 1)),
    transparent
  );
}
</style>
