/**
 * 账号级实时信号客户端（单连接、多订阅者）。
 *
 * 设计：整个应用（每个窗口）只维持 **一条** Socket.IO 连接，服务端只发
 * **一个** 事件 `realtime_signal`（payload.signal 区分业务域）。各页面/组件
 * 通过 `subscribeRealtimeSignal` 注册回调，收到信号后调用自己轮询器的
 * `wake()`——状态从「2–5s 轮询」变成「变化即刷新 + 30–60s 兜底」。
 *
 * 为什么不复用 `createNotificationWebSocket`：那个工厂是按「一类通知一条连接」
 * 设计的，多个页面各自调用会开出多条连接。这里是全局单例，只在 App.vue
 * 建立/断开（凭证变化时重连），组件只订阅。
 *
 * 连接失败/服务端不可用时的兜底：各页面保留低频轮询（见 use-adaptive-polling），
 * 因此丢一次信号最多晚一个兜底周期，不会卡死。
 */

import { readonly, ref } from 'vue'
import io, { Socket } from 'socket.io-client'
import { socketConnectionUrl, socketPath } from '@/shared/config'
import {
  onConnectionRestored,
  reportConnectionFailure,
} from '@/shared/services/connection-watchdog'

export type RealtimeSignal = {
  signal: string
  payload?: Record<string, unknown>
}

const SUBSCRIBE_ACK_TIMEOUT_MS = 5000
const SUBSCRIBE_EVENT = 'subscribe_realtime'
const UNSUBSCRIBE_EVENT = 'unsubscribe_realtime'
const SIGNAL_EVENT = 'realtime_signal'

const signalListeners = new Set<(payload: RealtimeSignal) => void>()
const isReadyRef = ref(false)

let socket: Socket | null = null
let currentToken = ''
let subscribed = false

/** 订阅是否已建立（用于调用方决定是否进一步降频；只读）。 */
export const realtimeSignalReady = readonly(isReadyRef)

export const subscribeRealtimeSignal = (
  handler: (payload: RealtimeSignal) => void,
): (() => void) => {
  signalListeners.add(handler)
  return () => {
    signalListeners.delete(handler)
  }
}

const dispatch = (payload: unknown) => {
  if (!payload || typeof payload !== 'object') return
  const data = payload as RealtimeSignal
  if (!data.signal) return
  for (const listener of signalListeners) {
    try {
      listener(data)
    } catch (error) {
      console.warn('[realtime-signal] listener failed', error)
    }
  }
}

const subscribeRoom = () => {
  if (!socket?.connected || subscribed) return
  socket.timeout(SUBSCRIBE_ACK_TIMEOUT_MS).emit(
    SUBSCRIBE_EVENT,
    (error: Error | null, response?: { ok?: boolean }) => {
      if (error || !response?.ok) {
        subscribed = false
        isReadyRef.value = false
        console.warn('[realtime-signal] subscribe failed', error || response)
        return
      }
      subscribed = true
      isReadyRef.value = true
    },
  )
}

const resetState = () => {
  subscribed = false
  isReadyRef.value = false
}

export const connectRealtimeSignal = (token: string) => {
  const nextToken = String(token || '').trim()
  if (!nextToken) {
    disconnectRealtimeSignal()
    return
  }
  if (socket && currentToken === nextToken) {
    if (socket.connected) subscribeRoom()
    else socket.connect()
    return
  }

  disconnectRealtimeSignal()
  currentToken = nextToken
  socket = io(socketConnectionUrl, {
    auth: (callback) => callback({ token: currentToken }),
    path: socketPath,
    // 与既有通知通道一致：只走 websocket，避免 polling→websocket 升级竞态
    transports: ['websocket'],
    reconnection: true,
    reconnectionDelay: 1000,
    reconnectionDelayMax: 5000,
    reconnectionAttempts: 5,
  })
  socket.on('connect', () => subscribeRoom())
  socket.on('disconnect', (reason) => {
    resetState()
    // 主动 disconnect（登出/换账号/页面卸载）不算故障
    if (reason === 'io client disconnect') return
    reportConnectionFailure('realtime-signal:disconnect')
  })
  socket.on('connect_error', () => {
    resetState()
    reportConnectionFailure('realtime-signal:connect_error')
  })
  // 关键：socket.io 默认重试 5 次后**彻底放弃**（实测断网 30s 不再重连）。
  // 交给连接探针：服务端恢复时由它触发本函数重建连接。
  socket.on('reconnect_failed', () => {
    resetState()
    reportConnectionFailure('realtime-signal:reconnect_failed')
  })
  socket.on(SIGNAL_EVENT, dispatch)
}

/**
 * 连接探针恢复后重建实时信号连接。
 *
 * 为什么要「销毁重建」而不是 `socket.connect()`：socket.io 在
 * `reconnect_failed` 之后内部的重连管理器已停摆，直接 connect 只尝试一次；
 * 重建实例才会重置那 5 次配额，避免「恢复了但只撑一下又死」。
 */
const recoverRealtimeSignal = () => {
  if (!currentToken) return
  const token = currentToken
  disconnectRealtimeSignal()
  connectRealtimeSignal(token)
}

// 注册到连接探针：恢复后立即重建（探针内部已做串行 + 抖动）
onConnectionRestored(recoverRealtimeSignal)

export const disconnectRealtimeSignal = () => {
  resetState()
  if (!socket) {
    currentToken = ''
    return
  }
  try {
    if (socket.connected) socket.emit(UNSUBSCRIBE_EVENT)
    socket.off(SIGNAL_EVENT, dispatch)
    socket.disconnect()
  } catch (error) {
    console.warn('[realtime-signal] disconnect failed', error)
  }
  socket = null
  currentToken = ''
}
