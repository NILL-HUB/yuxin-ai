import { computed, onUnmounted, ref, watch, type Ref } from 'vue'
import { socketConnectionUrl, socketPath } from '@/shared/config'
import { useCredentialStore } from '@/shared/stores/credential'
import { getCredentialAccessToken } from '@/shared/utils/auth'
import io, { Socket } from 'socket.io-client'

type SubscriptionAck = {
  ok?: boolean
  channel?: string
  error?: string
}

type NotificationSocketOptions = {
  connectLogMessage: string
  notificationEvent: string
  receiveLogMessage: string
  subscribeEvent: string
  subscribeFailureLogMessage: string
  unsubscribeEvent: string
}

type NotificationHandler<TNotification> = (notification: TNotification) => void

const SUBSCRIBE_ACK_TIMEOUT_MS = 5000

export const createNotificationWebSocket = <TNotification>(
  options: NotificationSocketOptions,
) => {
  return (enabled?: Ref<boolean>) => {
    const credentialStore = useCredentialStore()
    const socket = ref<Socket | null>(null)
    const isConnected = ref(false)
    const subscribedChannel = ref('')
    const notificationHandler = ref<NotificationHandler<TNotification> | null>(null)
    const accessToken = computed(() => getCredentialAccessToken(credentialStore.credential))
    // 门控：通知通道是用户域能力，admin 上下文下不应建立连接（缺少消费者，且
    // 会拿用户域 token 去握手，撞上已吊销会话时污染控制台）。默认无门控=始终允许。
    const isGateOpen = computed(() => (enabled ? enabled.value : true))
    const isEnabled = computed(() => Boolean(accessToken.value) && isGateOpen.value)

    const removeNotificationListener = () => {
      if (!socket.value || !notificationHandler.value) {
        notificationHandler.value = null
        return
      }

      socket.value.off(options.notificationEvent, notificationHandler.value)
      notificationHandler.value = null
    }

    const subscribeNotifications = () => {
      if (!socket.value?.connected || !isEnabled.value || subscribedChannel.value) {
        return
      }

      socket.value.timeout(SUBSCRIBE_ACK_TIMEOUT_MS).emit(
        options.subscribeEvent,
        (error: Error | null, response?: SubscriptionAck) => {
          if (error || !response?.ok || !response.channel) {
            subscribedChannel.value = ''
            console.warn(options.subscribeFailureLogMessage, error || response)
            return
          }

          subscribedChannel.value = response.channel
        },
      )
    }

    const unsubscribeNotifications = () => {
      if (!socket.value || !subscribedChannel.value) {
        subscribedChannel.value = ''
        return
      }

      if (socket.value.connected) {
        socket.value.emit(options.unsubscribeEvent)
      }

      subscribedChannel.value = ''
    }

    const updateSocketAuth = () => {
      if (!socket.value) {
        return
      }

      socket.value.auth = {
        token: accessToken.value,
      }
    }

    const initializeSocket = () => {
      if (socket.value || !isEnabled.value) {
        return
      }

      socket.value = io(socketConnectionUrl, {
        auth: (callback) => {
          callback({
            token: accessToken.value,
          })
        },
        path: socketPath,
        // Avoid polling->websocket upgrade races; App.vue already falls back to HTTP polling.
        transports: ['websocket'],
        reconnection: true,
        reconnectionDelay: 1000,
        reconnectionDelayMax: 5000,
        reconnectionAttempts: 5,
      })

      socket.value.on('connect', () => {
        isConnected.value = true
        subscribedChannel.value = ''
        console.log(options.connectLogMessage)
        subscribeNotifications()
      })

      socket.value.on('disconnect', () => {
        isConnected.value = false
        subscribedChannel.value = ''
        console.log('[WebSocket] Disconnected')
      })

      socket.value.on('connect_error', (error) => {
        isConnected.value = false
        subscribedChannel.value = ''
        console.error('[WebSocket] Connection error:', error)
      })
    }

    const subscribeToNotifications = (callback: (notification: TNotification) => void) => {
      if (!socket.value) {
        initializeSocket()
      }

      if (!socket.value) {
        return
      }

      removeNotificationListener()

      const handler = (notification: TNotification) => {
        console.log(options.receiveLogMessage, notification)
        callback(notification)
      }

      notificationHandler.value = handler
      socket.value.on(options.notificationEvent, handler)
    }

    const disconnect = () => {
      if (!socket.value) {
        return
      }

      removeNotificationListener()
      unsubscribeNotifications()
      socket.value.disconnect()
      socket.value = null
      isConnected.value = false
      subscribedChannel.value = ''
    }

    watch(
      [isEnabled, accessToken],
      ([enabled, nextToken], oldValue) => {
        const previousToken = oldValue?.[1]

        // 门控关闭（如进入 admin 上下文）或令牌失效：断开并停止一切订阅。
        if (!enabled || !nextToken) {
          disconnect()
          return
        }

        if (!socket.value) {
          initializeSocket()
          return
        }

        updateSocketAuth()

        if (previousToken && previousToken !== nextToken && socket.value.connected) {
          subscribedChannel.value = ''
          socket.value.disconnect()
          socket.value.connect()
          return
        }

        if (!socket.value.connected) {
          socket.value.connect()
          return
        }

        subscribeNotifications()
      },
      { immediate: true },
    )

    onUnmounted(() => {
      disconnect()
    })

    return {
      isConnected,
      isEnabled,
      isReady: computed(() => isEnabled.value && isConnected.value && Boolean(subscribedChannel.value)),
      initializeSocket,
      subscribeToNotifications,
      disconnect,
    }
  }
}
