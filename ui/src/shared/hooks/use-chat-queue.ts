/**
 * 对话排队（单一权威）：运行中提交 → 选择「立即发送（打断）/ 排队等待」，
 * 队列存服务端 Redis，多端共享；当前轮结束后由在线端认领并自动发送下一条。
 *
 * 与入口的分工：
 * - 本 hook 只负责队列状态、选择弹窗、轮询与「认领 → 交给入口发送 → ack/release」；
 * - 真正的发送与流式渲染完全复用各入口既有 handleSubmit（零重构）；
 * - 「立即发送」的停止动作由入口执行（各入口停止接口不同），本 hook 只返回待发送内容。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { createAdaptivePolling } from '@/shared/hooks/use-adaptive-polling'
import {
  chatQueueApi,
  type ChatQueueApi,
  type ChatQueueItem,
} from '@/shared/services/chat-queue'

export interface ChatQueueSubmitPayload {
  query: string
  imageUrls?: string[]
  audioUrls?: string[]
  videoUrls?: string[]
  deviceId?: string | null
}

export interface UseChatQueueOptions {
  /** 入口标识（仅用于唯一性与调试；队列本身按会话存在服务端） */
  scope: string
  getConversationId: () => string
  /** 当前会话是否仍在执行一轮（入口自己的 loading / run 状态） */
  isRunning: () => boolean
  /**
   * 发起一次发送。返回 false（或被 reject）表示没有真正发起，队列项会退回队首。
   * 注意：**不要等待整轮流结束**——SSE 建立即返回即可，否则 ack 会拖到下一轮。
   */
  sendQueued: (item: ChatQueueItem) => boolean | Promise<boolean>
  onError?: (message: string) => void
  /** 轮询间隔（会话页常驻；用于跨端同步与自动续跑） */
  pollIntervalMs?: number
  /** 队列接口面：默认用户侧路由；管理端调试传入 admin 版本。 */
  api?: ChatQueueApi
  /**
   * 是否允许由本端认领并发送（默认 true）。
   * run 化入口（小钰）设为 false：下一条由服务端自动派发，本端只负责展示/接管。
   */
  enableClientDispatch?: boolean
}

const DEFAULT_POLL_INTERVAL_MS = 4000

const intOrZero = (value: unknown): number => {
  const parsed = Number(value)
  return Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : 0
}

export const useChatQueue = (options: UseChatQueueOptions) => {
  const { t } = useI18n()
  const items = ref<ChatQueueItem[]>([])
  const paused = ref(false)
  const serverRunning = ref(false)
  const activeRunId = ref('')
  /** 正在执行的排队项（跨端共享，用于队列条展示「已消费」） */
  const activeQueueItemId = ref('')
  const activeQueueQuery = ref('')
  const activeMessageId = ref('')
  const activeFrameCount = ref(0)
  const refreshing = ref(false)
  const claiming = ref(false)
  const choiceVisible = ref(false)
  const pendingPayload = ref<ChatQueueSubmitPayload | null>(null)

  const hasQueued = computed(() => items.value.length > 0)
  const pollIntervalMs = options.pollIntervalMs ?? DEFAULT_POLL_INTERVAL_MS
  const api = options.api ?? chatQueueApi

  let dispatching = false
  let disposeToken = 0
  // 队列状态走自适应轮询：4s 起，无变化退到 30s；页面隐藏暂停。
  // 服务端队列变化（入队/认领/暂停）由 realtime 信号唤醒（见各入口订阅）。
  const queuePoller = createAdaptivePolling({
    run: () => refresh(),
    activeMs: pollIntervalMs,
    idleMs: 30_000,
    idleAfter: 3,
  })

  const reportError = (message: string) => {
    options.onError?.(message)
  }

  const conversationId = () => String(options.getConversationId() || '').trim()

  const canDispatch = () =>
    Boolean(conversationId()) &&
    !paused.value &&
    !options.isRunning() &&
    !serverRunning.value &&
    hasQueued.value

  const refresh = async (): Promise<boolean> => {
    const cid = conversationId()
    if (!cid) {
      // 会话准备中/未选中：清空本地快照，避免把上一个会话的队列显示到新会话。
      const changed =
        items.value.length > 0 || paused.value || serverRunning.value || Boolean(activeRunId.value)
      items.value = []
      paused.value = false
      serverRunning.value = false
      return changed
    }
    if (refreshing.value) return false
    const token = disposeToken
    const before = JSON.stringify([
      items.value.map((item) => item.id),
      paused.value,
      serverRunning.value,
      activeRunId.value,
    ])
    refreshing.value = true
    let changed = false
    try {
      const resp = await api.get(cid)
      if (token !== disposeToken) return false
      const data = resp.data
      items.value = Array.isArray(data?.items) ? data.items : []
      paused.value = Boolean(data?.paused)
      serverRunning.value = Boolean(data?.running)
      activeRunId.value = String(data?.active_run_id || '')
      activeQueueItemId.value = String(data?.active_queue_item_id || '')
      activeQueueQuery.value = String(data?.active_queue_query || '')
      activeMessageId.value = String(data?.active_message_id || '')
      activeFrameCount.value = intOrZero(data?.active_frame_count)
      changed =
        before !==
        JSON.stringify([
          items.value.map((item) => item.id),
          paused.value,
          serverRunning.value,
          activeRunId.value,
        ])
    } catch {
      // 轮询失败静默：网络抖动不应反复弹错误提示
    } finally {
      refreshing.value = false
    }
    // 跨端场景：另一端结束/暂停变化后，本端在空闲时自动续跑。
    if (canDispatch()) void maybeDispatch()
    return changed
  }

  const maybeDispatch = async (): Promise<void> => {
    // run 化入口：下一条由服务端派发，本端不再认领，避免两端各发一次。
    if (options.enableClientDispatch === false) return
    if (dispatching || !canDispatch()) return
    const cid = conversationId()
    dispatching = true
    claiming.value = true
    try {
      const resp = await api.claim(cid)
      const claimed = resp.data
      const item = claimed?.item
      if (!item) {
        // 队列空了或已被另一端认领：同步一次展示
        await refresh()
        return
      }
      // 立即从本地列表移除，避免下一轮 refresh 前重复展示
      items.value = items.value.filter((row) => row.id !== item.id)
      let started = false
      try {
        started = Boolean(await options.sendQueued(item))
      } catch {
        started = false
      }
      if (started) {
        await api.ack(cid, item.id, claimed.claim_token || '')
      } else {
        await api.release(cid, item.id, claimed.claim_token || '')
        reportError(t('chat.queue.sendFailed'))
        await refresh()
      }
    } catch {
      // 认领失败（网络/并发）：下一轮轮询会重试
    } finally {
      dispatching = false
      claiming.value = false
    }
  }

  const enqueue = async (payload: ChatQueueSubmitPayload): Promise<boolean> => {
    const cid = conversationId()
    const text = String(payload.query || '').trim()
    if (!cid) {
      reportError(t('chat.queue.sessionNotReady'))
      return false
    }
    if (!text) return false
    try {
      await api.enqueue(cid, {
        query: text,
        image_urls: payload.imageUrls || [],
        audio_urls: payload.audioUrls || [],
        video_urls: payload.videoUrls || [],
        device_id: payload.deviceId ?? null,
      })
      await refresh()
      return true
    } catch (error) {
      reportError(error instanceof Error ? error.message : t('chat.queue.enqueueFailed'))
      return false
    }
  }

  const remove = async (itemId: string) => {
    const cid = conversationId()
    if (!cid) return
    const previous = items.value
    items.value = items.value.filter((row) => row.id !== itemId)
    try {
      await api.remove(cid, itemId)
    } catch {
      items.value = previous
      reportError(t('chat.queue.removeFailed'))
    }
  }

  const pause = async () => {
    const cid = conversationId()
    if (!cid) return
    paused.value = true
    try {
      await api.setPaused(cid, true)
    } catch {
      // 暂停失败不影响本次停止；下一轮 refresh 会以服务端为准
    }
  }

  const resume = async () => {
    const cid = conversationId()
    if (!cid) return
    paused.value = false
    try {
      await api.setPaused(cid, false)
    } catch {
      reportError(t('chat.queue.resumeFailed'))
      await refresh()
      return
    }
    if (options.enableClientDispatch === false) {
      // 只清暂停标记；服务端会在当前 run 结束时自动派发下一条。
      await refresh()
      return
    }
    await maybeDispatch()
  }

  /** 运行中提交时打开「立即发送 / 排队等待」选择；返回是否接管了本次提交。 */
  const openChoice = (payload: ChatQueueSubmitPayload): boolean => {
    if (!options.isRunning()) return false
    pendingPayload.value = payload
    choiceVisible.value = true
    return true
  }

  const closeChoice = () => {
    choiceVisible.value = false
    pendingPayload.value = null
  }

  /** 选择「排队等待」：入队后关闭弹窗。 */
  const chooseQueue = async (): Promise<boolean> => {
    const payload = pendingPayload.value
    if (!payload) return false
    const ok = await enqueue(payload)
    if (ok) closeChoice()
    return ok
  }

  /** 选择「立即发送（打断）」：取走待发送内容，由入口停止当前轮后发送。 */
  const consumePending = (): ChatQueueSubmitPayload | null => {
    const payload = pendingPayload.value
    closeChoice()
    return payload
  }

  /** 入口在一轮结束时调用：正常结束触发下一条；用户停止不触发（队列已被暂停）。 */
  const notifyRoundFinished = (optionsArg: { stoppedByUser?: boolean } = {}) => {
    if (optionsArg.stoppedByUser) return
    void maybeDispatch()
  }

  const startPolling = () => {
    queuePoller.start() // immediate=true：启动即拉一次
  }

  /** 收到 realtime `chat_queue` 信号时唤醒（入队/认领/跨端变化）。 */
  const wakePolling = () => {
    queuePoller.wake()
  }

  const stopPolling = () => {
    queuePoller.stop()
    disposeToken += 1
    items.value = []
    paused.value = false
    serverRunning.value = false
    activeRunId.value = ''
    activeMessageId.value = ''
    activeFrameCount.value = 0
    choiceVisible.value = false
    pendingPayload.value = null
  }

  return {
    scope: options.scope,
    items,
    paused,
    serverRunning,
    activeRunId,
    activeQueueItemId,
    activeQueueQuery,
    activeMessageId,
    activeFrameCount,
    refreshing,
    claiming,
    hasQueued,
    choiceVisible,
    pendingPayload,
    refresh,
    maybeDispatch,
    enqueue,
    remove,
    pause,
    resume,
    openChoice,
    closeChoice,
    chooseQueue,
    consumePending,
    notifyRoundFinished,
    startPolling,
    wakePolling,
    stopPolling,
  }
}
