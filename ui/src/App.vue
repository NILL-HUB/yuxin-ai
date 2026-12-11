<script setup lang="ts">
import { computed, ref, watch, onMounted, onUnmounted, type Ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import DocumentIndexNotification from '@/shared/components/DocumentIndexNotification.vue'
import AgentNotification from '@/shared/components/AgentNotification.vue'
import DesktopTitleBar from '@/shared/components/DesktopTitleBar.vue'
import DesktopUpdateModal from '@/shared/components/DesktopUpdateModal.vue'
import { useDocumentIndexNotificationWebSocket } from '@/shared/hooks/use-document-index-notification-websocket'
import { useDocumentIndexNotificationPolling } from '@/shared/hooks/use-document-index-notification-polling'
import { useAgentNotificationWebSocket } from '@/shared/hooks/use-agent-notification-websocket'
import { useAgentNotificationPolling } from '@/shared/hooks/use-agent-notification-polling'
import {
  useArtifactNotificationWebSocket,
  type ArtifactReadyPayload,
} from '@/shared/hooks/use-artifact-notification-websocket'
import { useArtifactBackfillStore } from '@/shared/stores/artifact-backfill'
import { useCredentialStore } from '@/shared/stores/credential'
import { getCredentialAccessToken } from '@/shared/utils/auth'
import {
  connectRealtimeSignal,
  disconnectRealtimeSignal,
} from '@/shared/services/realtime-signal'
import type { DocumentIndexNotification as DocumentNotificationType } from '@/shared/models/notification'
import type { AgentNotification as AgentNotificationType } from '@/shared/models/agent-notification'
import { useI18n } from 'vue-i18n'
import arcoEnUS from '@arco-design/web-vue/es/locale/lang/en-us'
import arcoZhCN from '@arco-design/web-vue/es/locale/lang/zh-cn'
import { useActiveTheme } from '@/shared/theme'
import { useRealm } from '@/shared/hooks/use-realm'
import { isDesktopClient } from '@/shared/config'


// 桌面环境（Electron）：窗口采用 titleBarStyle:hidden，自绘标题栏只作悬浮拖拽层。
// 顶部保留一条 36px 细留白，内容栏从留白下方开始，胶囊按钮在留白里垂直居中
// （2026-12-10 用户口径：菜单栏不动、按钮不压内容、留白内居中）。
// Web 部署无标题栏，CSS 变量归零，布局不受影响。
const isDesktop = isDesktopClient()
const route = useRoute()
const router = useRouter()
// 组件窗口（/widget）不渲染标题栏，也不占标题栏高度（无边框透明窗口）
const isWidgetRoute = computed(() => route.path === '/widget')
const titlebarHeight = computed(() => (isDesktop && !isWidgetRoute.value ? '36px' : '0px'))

// 获取通知组件的引用
const documentNotificationRef = ref<InstanceType<typeof DocumentIndexNotification>>()
const agentNotificationRef = ref<InstanceType<typeof AgentNotification>>()
const POLLING_FALLBACK_DELAY = 3000
// 组件（/widget）切回完整面板时的导航请求：主进程 app:navigate → 主窗口路由跳转。
// 只在主窗口生效（组件窗口没有这个监听）。
let offDesktopNavigate: (() => void) | null = null

const { locale } = useI18n()
const arcoLocale = computed(() => (locale.value === 'en-US' ? arcoEnUS : arcoZhCN))

// 初始化文档索引通知 WebSocket 监听
// 通知通道（文档索引 / Agent 构建 / 成品就绪）是用户域能力，admin 上下文下
// 既无展示位、又会拿用户域 token 去握手，故按 realm 门控，仅在非 admin 时启用。
const { isAdmin } = useRealm()
// 用户端与 admin 端的主题互相独立：按当前 realm 只应用对应作用域
useActiveTheme(() => (isAdmin.value ? 'admin' : 'user'))
const notificationGateOpen = computed(() => !isAdmin.value)

const {
  subscribeToNotifications,
  isEnabled: isDocumentNotificationEnabled,
  isReady: isDocumentNotificationReady,
} = useDocumentIndexNotificationWebSocket(notificationGateOpen)

// 初始化文档索引通知轮询备选方案
const { startPolling, stopPolling } = useDocumentIndexNotificationPolling()

// 初始化 Agent 通知 WebSocket 监听
const {
  subscribeToNotifications: subscribeToAgentNotifications,
  isEnabled: isAgentNotificationEnabled,
  isReady: isAgentNotificationReady,
} = useAgentNotificationWebSocket(notificationGateOpen)

// 初始化「成品就绪」回填监听：异步渲染/剪辑完成后把播放器插回原消息。
// 无需轮询兜底——产物已持久化到消息（刷新后由历史接口带回），本通道只负责即时补挂。
// 同属用户域通道，admin 上下文下按 realm 门控不建立连接。
const { subscribeToNotifications: subscribeToArtifactNotifications } =
  useArtifactNotificationWebSocket(notificationGateOpen)
const artifactBackfillStore = useArtifactBackfillStore()

// 初始化 Agent 通知轮询备选方案
const { startPolling: startAgentPolling, stopPolling: stopAgentPolling } =
  useAgentNotificationPolling()

// 账号实时信号（单连接、多订阅者）：状态变化由服务端推送，各页面轮询降为兜底。
// 与其它通知通道同属用户域，admin 上下文下不建立连接。
const credentialStore = useCredentialStore()
const realtimeSignalToken = computed(() => getCredentialAccessToken(credentialStore.credential))
watch(
  [realtimeSignalToken, notificationGateOpen],
  ([token, gateOpen]) => {
    if (gateOpen && token) connectRealtimeSignal(token)
    else disconnectRealtimeSignal()
  },
  { immediate: true },
)

const handleDocumentNotifications = (notifications: DocumentNotificationType[]) => {
  notifications.forEach((notification) => {
    documentNotificationRef.value?.addNotification(notification)
  })
}

const handleAgentNotifications = (notifications: AgentNotificationType[]) => {
  notifications.forEach((notification) => {
    agentNotificationRef.value?.addNotification(notification)
  })
}

const createPollingFallbackController = (
  isEnabled: Ref<boolean>,
  isReady: Ref<boolean>,
  start: () => void,
  stop: () => void,
) => {
  let fallbackTimer: ReturnType<typeof setTimeout> | null = null
  let hasBeenReady = false

  const clearFallbackTimer = () => {
    if (!fallbackTimer) {
      return
    }

    clearTimeout(fallbackTimer)
    fallbackTimer = null
  }

  const startFallback = () => {
    if (hasBeenReady) {
      start()
      return
    }

    if (fallbackTimer) {
      return
    }

    fallbackTimer = setTimeout(() => {
      fallbackTimer = null
      if (!isReady.value) {
        start()
      }
    }, POLLING_FALLBACK_DELAY)
  }

  const stopFallback = () => {
    clearFallbackTimer()
    stop()

    if (isReady.value) {
      hasBeenReady = true
    }
  }

  watch(
    [isEnabled, isReady],
    ([enabled, ready]) => {
      if (!enabled) {
        stopFallback()
        return
      }

      if (ready) {
        stopFallback()
        return
      }

      startFallback()
    },
    { immediate: true },
  )

  return () => {
    clearFallbackTimer()
    stop()
  }
}

const stopDocumentPollingFallback = createPollingFallbackController(
  isDocumentNotificationEnabled,
  isDocumentNotificationReady,
  () => {
    startPolling(handleDocumentNotifications)
  },
  stopPolling,
)

const stopAgentPollingFallback = createPollingFallbackController(
  isAgentNotificationEnabled,
  isAgentNotificationReady,
  () => {
    startAgentPolling(handleAgentNotifications)
  },
  stopAgentPolling,
)

onMounted(() => {
  const desktopBridge = (
    window as unknown as {
      yujianwoDesktop?: {
        onNavigate?: (cb: (payload: { path?: string; query?: Record<string, string> }) => void) => () => void
      }
    }
  ).yujianwoDesktop
  offDesktopNavigate =
    desktopBridge?.onNavigate?.((payload) => {
      // 只有完整面板窗口消费导航；组件窗口收到时忽略，避免被主窗的动作带走
      if (isWidgetRoute.value) return
      const path = String(payload?.path || '/home')
      void router.push({ path, query: payload?.query || {} })
    }) || null

  // 订阅文档索引完成通知（WebSocket 优先）
  subscribeToNotifications((notification: DocumentNotificationType) => {
    documentNotificationRef.value?.addNotification(notification)
  })

  // 订阅 Agent 完成通知
  subscribeToAgentNotifications((notification: AgentNotificationType) => {
    agentNotificationRef.value?.addNotification(notification)
  })

  // 订阅「成品就绪」回填：把产物寄存到 store，由渲染该消息的组件按 message_id 取用
  subscribeToArtifactNotifications((payload: ArtifactReadyPayload) => {
    const artifact = payload?.artifact
    if (!artifact || !payload?.message_id)
      return
    artifactBackfillStore.addArtifact(String(payload.message_id), artifact)
  })

  // 连接健康探针（2026-12-10）：只在前台探测；断网恢复后按队列 + 抖动
  // 统一重连实时通道、唤醒轮询、重接管进行中的对话流。
  void (async () => {
    try {
      const { startConnectionWatchdog } = await import('@/shared/services/connection-watchdog')
      startConnectionWatchdog()
    } catch {
      /* 探针不可用不影响主流程 */
    }
  })()

  // 手机 App 设备注册 + 网关连接（2026-12-05）：把本机登记成「网关型设备」
  // （bridge_origin 传占位值 `gateway://device`），再主动外连 `/device` 命名空间，
  // 服务端才能经网关下发「读本机文件」请求。非 App 环境为空操作；
  // 失败静默——只影响服务端主动读本机文件，不影响普通对话。
  void (async () => {
    try {
      const { registerMobileDevice } = await import('@/shared/utils/mobile-device-registry')
      const { ok } = await registerMobileDevice()
      if (!ok) return
      const { startDeviceGateway } = await import('@/shared/services/mobile-device-gateway')
      startDeviceGateway()
    } catch {
      /* 静默 */
    }
  })()
})

onUnmounted(() => {
  offDesktopNavigate?.()
  offDesktopNavigate = null

  stopDocumentPollingFallback()
  stopAgentPollingFallback()
  disconnectRealtimeSignal()
})
</script>

<template>
  <a-config-provider :locale="arcoLocale">
    <div
      class="h-full w-full flex flex-col"
      :style="{ '--desktop-titlebar-h': titlebarHeight }"
    >
      <!-- 文档索引完成通知组件 -->
      <document-index-notification ref="documentNotificationRef" />

      <!-- Agent 构建完成通知组件 -->
      <agent-notification ref="agentNotificationRef" />

      <!-- 路由视图（桌面端各页面自行用 calc 扣除标题栏高度） -->
      <router-view />
    </div>
    <!-- 桌面自绘标题栏：fixed 悬浮于窗口顶部（仅 Electron 环境渲染） -->
    <desktop-title-bar v-if="isDesktop && !isWidgetRoute" />
    <!-- 桌面端更新弹窗：发现新版本时展示版本与更新历程（下载/安装由主进程自动完成） -->
    <desktop-update-modal v-if="isDesktop && !isWidgetRoute" />
  </a-config-provider>
</template>

<style scoped></style>
