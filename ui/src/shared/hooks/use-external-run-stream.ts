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
import { onMounted, onUnmounted, ref, watch, type Ref } from 'vue'
import { connectRunStream } from '@/shared/utils/run-stream'
import { onConnectionRestored } from '@/shared/services/connection-watchdog'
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
  /** 正在接管的消息 id（供入口判断「这条消息是否由本端接管渲染」）。
   * 必须暴露：入口的 loading 条件通常是 `item.id === message_id`，而换端后
   * message_id 是本端发送变量、恒为空 → 外部 run 永远被判成「已完成」。 */
  const attachedMessageId = ref('')
  let controller: AbortController | null = null
  // 探测到的「该会话进行中 run」：与队列快照合并且以队列优先（队列项有服务端派发语义）。
  // 探测时机由入口控制（loadHistory 之后调用 refreshProbe）：若探测早于历史加载，
  // 占位消息会被 init 覆盖（messages = merge(history)），流事件便落在孤立对象上。
  const probedRunId = ref('')
  const probedMessageId = ref('')
  // 已收口的 run：终态后队列快照/探测可能仍短暂指向它，重复订阅会从头回放、
  // 造成步骤与答案重复。每个 run 只接管一次。
  const finishedRunIds = new Set<string>()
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
      finishedRunIds.clear()
    },
  )

  const detach = () => {
    controller?.abort()
    controller = null
    attachedRunId.value = ''
  }

  const attach = async (runId: string, messageId: string) => {
    if (!runId || finishedRunIds.has(runId)) return
    if (attachedRunId.value === runId) return
    if (options.isOwnStreaming()) return
    const conversationId = String(options.getConversationId() || '').trim()
    if (!conversationId) return

    // 消息行可能尚未落库（规划阶段 probe 到 run 但 message_id 为空）：
    // 用 run 级占位 id 建消息，否则 attach 直接 return 且不会重探，
    // 表现就是「主面板看不到进行中的步骤」。真实 message_id 由 agent_start
    // 帧经 applyChatStreamEvent 采纳（state.message_id 仍为空以允许覆盖）。
    const placeholderMessageId = messageId || `external-run:${runId}`
    const message = await options.ensureMessage({
      runId,
      messageId: placeholderMessageId,
    })
    if (!message) return
    if (options.isOwnStreaming()) return

    detach()
    attachedRunId.value = runId
    attachedMessageId.value = String(
      (message as Record<string, unknown>).id || messageId || '',
    )
    // 外部 run 接管期间视为「本端正在流式」：进度卡/秒表/loading 语义与
    // 自己发起的轮次一致。否则卡片会显示「已完成」而任务坞仍显示运行中
    // （2026-12-01 实测：换端接管时 run 实际 running，界面却已完成）。
    try {
      (message as Record<string, unknown>).loading = true
    } catch {
      /* 只读对象忽略 */
    }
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
      // 订阅结束（终态/被接管）：清掉 loading，避免卡片一直转圈。
      try {
        (message as Record<string, unknown>).loading = false
      } catch {
        /* 只读对象忽略 */
      }
      // 本次订阅已结束（终态或被更新的 run 接管）：都不该再自动回到这个 run。
      finishedRunIds.add(runId)
      if (attachedRunId.value === runId) {
        attachedRunId.value = ''
        attachedMessageId.value = ''
        controller = null
        // 该 run 已收口：清掉探测值，避免后续新 run 被旧值遮蔽（等入口重新 probe）。
        // 只在「收口的正是当前探测值」时清：若探测已指向更新的 run（接管切换的
        // 竞态），清掉会把来源退回队列里的旧 run，重新订阅一个已完成的任务。
        if (probedRunId.value === runId) {
          probedRunId.value = ''
          probedMessageId.value = ''
        }
        try {
          await options.onFinished?.()
        } catch {
          // 收尾失败不影响后续轮询
        }
      }
    }
  }

  // 探测值是「服务端此刻的权威答案」，队列快照可能残留上一轮已完成的 run：
  // 两者冲突时以探测值为准（实测 2026-11-23：主面板接管到已完成的旧 run，
  // 新 run 的步骤看不到）。队列值只在探测为空时兜底（如 queued 尚未落会话）。
  const resolveActiveRunId = () =>
    probedRunId.value || String(readValue(options.activeRunId) || '').trim()
  const resolveActiveMessageId = () => {
    if (probedRunId.value) return probedMessageId.value
    return options.activeMessageId
      ? String(readValue(options.activeMessageId) || '').trim()
      : ''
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

  /**
   * 连接恢复后重新接管进行中的 run（拉流刷新）。
   *
   * 为什么必须做：`connectRunStream` 只重试 3 次（约 7 秒），断网稍久就放弃并
   * 提示「连接中断」。探针探测到恢复且仍在同一会话时：清掉「已收口」记忆
   * 并重新探测，把断网期间产生的事件按游标回放补齐。
   */
  let offRestored: (() => void) | null = null
  onMounted(() => {
    offRestored = onConnectionRestored(async () => {
      // 探针已按串行队列 + 抖动调度，这里只做「重新接管」这一件事
      const conversationId = String(options.getConversationId() || '').trim()
      if (!conversationId) return
      if (options.isOwnStreaming()) return
      // 允许重新接管：此前放弃过的 run 可能仍在后台跑
      const previouslyAttached = attachedRunId.value
      if (previouslyAttached) finishedRunIds.delete(previouslyAttached)
      await refreshProbe()
    })
  })
  onUnmounted(() => {
    offRestored?.()
    offRestored = null
  })

  return { attachedRunId, attachedMessageId, detach, refreshProbe }
}
