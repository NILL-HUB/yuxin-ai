/**
 * 会话级通知订阅工厂（统一实时信号版）。
 *
 * 2026-11-22：原先每条通知通道各建一条 Socket.IO 连接（文档索引 / Agent /
 * 成品就绪 / 主动动态 = 4 条），加上任务信号共 6 条。现在全部收敛到
 * `realtime-signal` 的**同一条**账号级连接，本工厂只做两件事：
 * 1. 按 `options.notificationEvent`（= 服务端 signal 名）过滤；
 * 2. 保持既有 hook 的对外接口不变（`subscribeToNotifications` / `isReady` …），
 *    调用方（App.vue / 各组件）零改动。
 *
 * 新增通知类型：在 `realtime_signal_service` 登记 signal 常量，用本工厂建 hook，
 * **禁止**再新建 socket 连接。
 */

import { computed, onUnmounted, type Ref } from 'vue'
import {
  realtimeSignalReady,
  subscribeRealtimeSignal,
} from '@/shared/services/realtime-signal'
import { useCredentialStore } from '@/shared/stores/credential'
import { getCredentialAccessToken } from '@/shared/utils/auth'

type NotificationSocketOptions = {
  /** 服务端 signal 名（如 document_index_notification） */
  notificationEvent: string
  receiveLogMessage: string
  /** 门控关闭/订阅失败时的告警前缀 */
  subscribeFailureLogMessage: string
}

type NotificationHandler<TNotification> = (notification: TNotification) => void

export const createNotificationWebSocket = <TNotification>(
  options: NotificationSocketOptions,
) => {
  return (enabled?: Ref<boolean>) => {
    const credentialStore = useCredentialStore()
    const signalName = options.notificationEvent
    const hasToken = computed(() =>
      Boolean(getCredentialAccessToken(credentialStore.credential)),
    )
    // 门控：通知通道是用户域能力，admin 上下文不建立/不订阅（与既有语义一致）
    const isGateOpen = computed(() => (enabled ? enabled.value : true))
    const isEnabled = computed(() => hasToken.value && isGateOpen.value)
    const isConnected = realtimeSignalReady
    const isReady = computed(() => isEnabled.value && realtimeSignalReady.value)

    let unsubscribe: (() => void) | null = null

    const subscribeToNotifications = (callback: NotificationHandler<TNotification>) => {
      if (!isEnabled.value) {
        console.warn(options.subscribeFailureLogMessage, 'notification channel gated off')
        return
      }
      unsubscribe?.()
      unsubscribe = subscribeRealtimeSignal(({ signal, payload }) => {
        if (signal !== signalName) return
        console.log(options.receiveLogMessage, payload)
        callback(payload as TNotification)
      })
    }

    const disconnect = () => {
      unsubscribe?.()
      unsubscribe = null
    }

    /** 兼容旧接口：连接由 App.vue 统一建立，这里无事可做。 */
    const initializeSocket = () => {}

    onUnmounted(disconnect)

    return {
      isConnected,
      isEnabled,
      isReady,
      initializeSocket,
      subscribeToNotifications,
      disconnect,
    }
  }
}
