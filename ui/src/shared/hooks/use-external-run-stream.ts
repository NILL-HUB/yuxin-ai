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
 *
 * 进入会话时恢复（2026-11-23）：可选传入 `probeActiveRun`，hook 在会话切换时
 * 主动查询「该会话是否有进行中的 run」并纳入接管源——刷新/换入口（组件 → 会话页）/
 * 换端后本端没有内存流引用，只靠队列快照（activeRunId）发现不了。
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
  /** 进入/切换会话时探测该会话进行中的 run（刷新与跨入口恢复的数据源） */
  probeActiveRun?: (conversationId: string) => Promise<{
    runId: string
    messageId: string
  } | null>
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
  // 探测到的「该会话进行中 run」：与队列快照合并且以队列优先（队列项有服务端派发语义）。
  // 探测时机由入口控制（loadHistory 之后调用 refreshProbe）：若探测早于历史加载，
  // 占位消息会被 init 覆盖（messages = merge(history)），流事件便落在孤立对象上。
  const probedRunId = ref('')
  const probedMessageId = ref('')
  let probeSeq = 0

  const refreshProbe = async () => {
    if (!options.probeActiveRun) return
    const conversationId = String(options.getConversationId() || '').trim()
    const seq = probeSeq + 1
    probeSeq = seq
    probedRunId.value = ''
    probedMessageId.value = ''
    if (!conversationId) return
    const found = await options.probeActiveRun(conversationId)
    // 探测期间用户可能已切走/又探测：只接受最新一次且仍属当前会话的结果
    if (seq !== probeSeq) return
    if (String(options.getConversationId() || '').trim() !== conversationId) return
    if (found?.runId) {
      probedRunId.value = found.runId
      probedMessageId.value = found.messageId
    }
  }

  // 会话切换即作废旧探测值（新会话的探测由入口在历史加载完后触发）
  watch(
    () => String(options.getConversationId() || '').trim(),
    () => {
      probeSeq += 1
      probedRunId.value = ''
      probedMessageId.value = ''
    },
  )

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

  const resolveActiveRunId = () => {
    const fromQueue = String(readValue(options.activeRunId) || '').trim()
    return fromQueue || probedRunId.value
  }
  const resolveActiveMessageId = () => {
    const fromQueue = options.activeMessageId
      ? String(readValue(options.activeMessageId) || '').trim()
      : ''
    return fromQueue || probedMessageId.value
  }

  watch(
    [resolveActiveRunId, resolveActiveMessageId],
    ([runId]) => {
      const current = String(runId || '').trim()
      if (!current || current === attachedRunId.value) return
      void attach(current, resolveActiveMessageId())
    },
    { immediate: true },
  )

  return { attachedRunId, detach, refreshProbe }
}
