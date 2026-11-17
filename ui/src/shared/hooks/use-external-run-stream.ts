/**
 * 外部 run 的逐字接管（服务端自动派发 / 多端同步）。
 *
 * 场景：队列任务由服务端派发（不是本端 handleSubmit 发起），但用户正打开着
 * 该会话。本 hook 发现 `active_run_id` 后订阅 `/runs/<id>/stream`，把事件交给
 * 入口自己的 `onEvent`（复用 applyChatStreamEvent 与计费/确认卡等业务回调），
 * 实现与手动发送一致的逐字体验。
 *
 * 去重：
 * - 同一 run 只订阅一次（attachedRunId）；
 * - 接管时在**运行中**创建空占位（不 reload 历史），从 `after=0` 回放，不会
 *   重复已落库内容；run 结束后由入口 reload 历史替换占位；
 * - 本端已有自己的活跃流时不接管，避免双渲染。
 */
import { ref, watch, type Ref } from 'vue'
import { connectRunStream } from '@/shared/utils/run-stream'
import type { StreamState } from '@/shared/views/chat-stream'

export interface ExternalRunMessage {
  [key: string]: unknown
}

export interface ExternalRunStreamOptions {
  getConversationId: () => string
  /** 本端是否已有自己发起的流（有则暂不接管） */
  isOwnStreaming: () => boolean
  /** 队列快照里的执行中 run（来自 useChatQueue） */
  activeRunId: Ref<string> | (() => string)
  activeMessageId?: Ref<string> | (() => string)
  /** 找到/创建占位消息；返回 null 表示本端不展示（如不在该会话） */
  ensureMessage: (info: {
    runId: string
    messageId: string
  }) => Promise<ExternalRunMessage | null> | ExternalRunMessage | null
  /** 处理单个 SSE 事件（入口复用 applyChatStreamEvent + 业务回调） */
  onEvent: (
    event: Record<string, unknown>,
    message: ExternalRunMessage,
    state: StreamState,
  ) => StreamState | void
  /** 订阅结束（run 终态/断线）：入口 reload 历史并清理占位 */
  onFinished?: () => Promise<void> | void
  /** 发现外部 run 但无法展示时的提示（可选） */
  onError?: (message: string) => void
  /** 管理端 run 的流地址/状态查询（默认用户端接口） */
  streamUrl?: (runId: string) => string
  getStatus?: (runId: string) => Promise<{ status?: string } | null>
}

const readValue = <T,>(source: Ref<T> | (() => T)): T => {
  return typeof source === 'function' ? source() : source.value
}

export const useExternalRunStream = (options: ExternalRunStreamOptions) => {
  const attachedRunId = ref('')
  let controller: AbortController | null = null

  const detach = () => {
    controller?.abort()
    controller = null
    attachedRunId.value = ''
  }

  const attach = async (runId: string, messageId: string) => {
    if (!runId || !messageId) return
    if (attachedRunId.value === runId) return
    if (options.isOwnStreaming()) return
    const conversationId = String(options.getConversationId() || '').trim()
    if (!conversationId) return

    const message = await options.ensureMessage({ runId, messageId })
    if (!message) return
    if (options.isOwnStreaming()) return

    detach()
    attachedRunId.value = runId
    const current = new AbortController()
    controller = current
    let state: StreamState = {
      position: 0,
      message_id: messageId,
      task_id: '',
      conversation_id: conversationId,
      billingEvents: [],
    }
    try {
      await connectRunStream({
        runId,
        after: 0,
        signal: current.signal,
        // 断线由 connectRunStream 用游标续传，不再从头重放（避免答案/计费重复）
        onCursor: () => {},
        onEvent: (event) => {
          const next = options.onEvent(
            event as unknown as Record<string, unknown>,
            message,
            state,
          )
          if (next) state = next
        },
        streamUrl: options.streamUrl,
        getStatus: options.getStatus,
      })
    } catch {
      // 主动 detach/网络断开：由 finally 统一收尾
    } finally {
      if (attachedRunId.value === runId) {
        attachedRunId.value = ''
        controller = null
        try {
          await options.onFinished?.()
        } catch {
          // 收尾失败不影响后续轮询
        }
      }
    }
  }

  watch(
    [
      () => readValue(options.activeRunId),
      () =>
        options.activeMessageId
          ? String(readValue(options.activeMessageId) || '')
          : '',
    ],
    ([runId]) => {
      const current = String(runId || '').trim()
      if (!current || current === attachedRunId.value) return
      const messageId = options.activeMessageId
        ? String(readValue(options.activeMessageId) || '').trim()
        : ''
      void attach(current, messageId)
    },
    { immediate: true },
  )

  return { attachedRunId, detach }
}
