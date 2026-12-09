/**
 * 组件内对话（`/widget`）：与桌面/移动端同源的发送与流式处理。
 *
 * 只做组件需要的**单会话**能力（发送/流式/停止/切换会话），不接队列打断与
 * 断点续传（组件窗口从点击到回答都在前台，且不是长会话主入口）。
 * 复用：useAssistantAgentChat、useGetConversationMessagesWithPage、
 * applyChatStreamEvent、ChatComposer/AiMessage —— 不新建第二套对话链路。
 */
import { computed, nextTick, reactive, ref } from 'vue'
import { QueueEvent } from '@/shared/config'
import {
  useAssistantAgentChat,
  useStopAssistantAgentChat,
} from '@/shared/hooks/use-assistant-agent'
import { useGetConversationMessagesWithPage } from '@/shared/hooks/use-conversation'
import { createChatRenderId, applyChatStreamEvent } from '@/shared/views/chat-stream'
import type { StreamState } from '@/shared/views/chat-stream'
import { connectRunStream } from '@/shared/utils/run-stream'
import { probeConversationActiveRun } from '@/shared/utils/active-run'
import { getConversationCredits } from '@/shared/services/conversation'
import {
  getChatRunStatus,
  getConversationActiveRun,
  stopChatRun,
} from '@/shared/services/assistant-agent'

/**
 * 组件侧 progress 兜底：确保 agent_progress 进入 message.agent_thoughts。
 *
 * 实测（2026-11-23 GUI）：组件收到 SSE 的 agent_progress（6 条）却没有任何进度卡，
 * 而同一事件在主面板正常渲染——差异出在组件这条流式路径上。这里按 event_id
 * 幂等补写（存在则合并 tool_input，否则追加），不依赖上游分支行为。
 */
const ensureProgressThought = (
  message: { agent_thoughts?: Record<string, unknown>[] },
  data: Record<string, unknown>,
) => {
  const progress = (data?.tool_input as { progress?: Record<string, unknown> } | undefined)?.progress
  if (!progress) return
  const eventId = String(data?.id || progress.event_id || '')
  if (!eventId) return
  if (!Array.isArray(message.agent_thoughts)) message.agent_thoughts = []
  const list = message.agent_thoughts
  const existing = list.find(
    (item) => String(item.id || '') === eventId && String(item.event || '') === 'agent_progress',
  )
  if (existing) {
    existing.tool_input = { ...(data?.tool_input as Record<string, unknown>) }
    return
  }
  list.push({
    id: eventId,
    position: list.length + 1,
    event: 'agent_progress',
    thought: String(data?.thought || ''),
    observation: String(data?.observation || ''),
    tool: String(data?.tool || ''),
    tool_input: { ...(data?.tool_input as Record<string, unknown>) },
    latency: Number(data?.latency || 0),
    created_at: 0,
  })
}

type WidgetMessage = {
  id: string
  conversation_id?: string
  query?: string
  image_urls?: string[]
  invoke_from?: string
  answer?: string
  answer_parts?: Record<string, unknown>[]
  artifacts?: Record<string, unknown>[]
  agent_thoughts?: Record<string, unknown>[]
  latency?: number
  total_token_count?: number
  credits?: number
  loading?: boolean
  /** 后端消息终态（normal/stop/timeout/error）；stop=用户停止（I-014） */
  status?: string
  /** 本轮内点击停止的本地标记（刷新前的即时反馈） */
  stopped?: boolean
  render_id?: string
  created_at?: number | string
}

export const useWidgetChat = () => {
  const { loading: chatLoading, handleAssistantAgentChat } = useAssistantAgentChat()
  const { handleStopAssistantAgentChat } = useStopAssistantAgentChat()
  const {
    loading: historyLoading,
    messages: historyMessages,
    loadConversationMessagesWithPage,
  } = useGetConversationMessagesWithPage()

  const conversationId = ref('')
  // 消息级算力消耗回填（与完整面板同一接口）：组件此前没有计费显示，用户看不到花销
  const messageCreditsById = ref<Record<string, number>>({})
  const sessionCredits = ref(0)

  const loadCredits = async (id: string) => {
    if (!id) {
      messageCreditsById.value = {}
      sessionCredits.value = 0
      return
    }
    try {
      const resp = await getConversationCredits(id)
      messageCreditsById.value = resp.data?.message_credits || {}
      sessionCredits.value = Number(resp.data?.total_credits || 0)
    } catch {
      // 回显失败不影响对话
    }
  }
  /** 流式占位（在历史消息之前，前端统一按"新在前"存放，展示时反转）。 */
  const streamingMessage = ref<WidgetMessage | null>(null)
  const streaming = ref(false)
  const error = ref('')

  let abortController: AbortController | null = null
  let taskId = ''
  // 已恢复过的 run：防止「恢复 → 终态 reload → 再次探测」在同一 run 上循环
  let resumedRunId = ''

  /** 展示顺序：旧 → 新。 */
  const displayMessages = computed<WidgetMessage[]>(() => {
    const history = (historyMessages.value as unknown as WidgetMessage[]).slice().reverse()
    return streamingMessage.value ? [...history, streamingMessage.value] : history
  })

  /**
   * 进入会话时恢复「进行中的 run」（刷新/重开组件/切会话后恢复工作步骤）。
   *
   * 组件窗口此前只在「本端发送后一直开着」时能看到流；把会话切走再切回、
   * 或重开组件窗口，历史里只有已落库内容，进行中的步骤无处可查。
   * 与主对话页同一数据源：会话 active-run 探测 + `/runs/<id>/stream?after=0` 回放。
   */
  const resumeActiveRun = async (id: string) => {
    const found = await probeConversationActiveRun(id)
    if (!found?.runId || found.runId === resumedRunId) return
    if (streaming.value) return
    resumedRunId = found.runId

    const history = historyMessages.value as unknown as WidgetMessage[]
    let target = history.find((item) => String(item.id || '') === found.messageId)
    if (target) {
      // 历史里已有这条消息：清空已落库进度，由 after=0 回放重建（answer 保留）
      target.agent_thoughts = []
      target.loading = true
      streamingMessage.value = null
    } else {
      // 换端换入口时历史里常常还没有这条消息（本轮还没落库）：新建占位。
      // **必须补回用户原始提问**，否则组件里只显示一条没有提问的助手卡，
      // 用户看不出「这是在回答什么」（2026-12-01 代码核对发现；其余入口
      // MyAppChatPanel / web-apps IndexView 均已用 getChatRunStatus 回填）。
      let queryText = ''
      try {
        const status = (await getChatRunStatus(found.runId)).data as
          | { query?: string }
          | undefined
        queryText = String(status?.query || '')
      } catch {
        // 取不到原始目标时留空占位（不阻塞进度回放）
      }
      target = reactive({
        id: found.messageId,
        conversation_id: id,
        query: queryText,
        image_urls: [],
        answer: '',
        answer_parts: [],
        artifacts: [],
        agent_thoughts: [],
        latency: 0,
        total_token_count: 0,
        loading: true,
        render_id: createChatRenderId('widget-resume'),
      })
      streamingMessage.value = target
    }

    let state: StreamState = {
      position: 0,
      message_id: found.messageId,
      task_id: '',
      conversation_id: id,
      billingEvents: [],
    }
    const controller = new AbortController()
    abortController = controller
    streaming.value = true
    try {
      await connectRunStream({
        runId: found.runId,
        after: 0,
        signal: controller.signal,
        onCursor: () => {},
        onEvent: (event) => {
          const result = applyChatStreamEvent(
            target as never,
            event as never,
            state,
          )
          state = result.state
          if (String((event as { event?: string }).event || '') === QueueEvent.agentEnd) {
            target!.loading = false
          }
        },
      })
    } catch {
      // 断线/取消：交给 finally 的 reload 兜底
    } finally {
      streaming.value = false
      abortController = null
      if (target) target.loading = false
      // 终态/断线后以落库内容为准（reload 不会再触发同一 run 的恢复）
      await loadHistory(id)
    }
  }

  const loadHistory = async (id: string) => {
    // 只有「切换会话」才清空已恢复标记：同一会话的终态 reload 不能清空，
    // 否则「恢复 → reload → 再探测」会在同一条仍在跑的 run 上反复接管。
    const switched = id !== conversationId.value
    if (switched) resumedRunId = ''
    conversationId.value = id
    streamingMessage.value = null
    error.value = ''
    if (!id) {
      historyMessages.value = []
      return
    }
    try {
      await loadConversationMessagesWithPage(id, true)
    } catch {
      error.value = 'historyFailed'
      return
    }
    void loadCredits(id)
    // 历史加载完成后再探测（探测早于加载会让占位被历史覆盖）
    void resumeActiveRun(id)
  }

  const reset = () => {
    conversationId.value = ''
    historyMessages.value = []
    streamingMessage.value = null
    streaming.value = false
    error.value = ''
  }

  const send = async (
    text: string,
    deviceId?: string,
    imageUrls: string[] = [],
    attachments: { audio_urls?: string[]; video_urls?: string[]; file_urls?: string[] } = {},
  ) => {
    const query = text.trim()
    const hasAttachments =
      imageUrls.length > 0 ||
      Boolean(attachments.audio_urls?.length) ||
      Boolean(attachments.video_urls?.length) ||
      Boolean(attachments.file_urls?.length)
    if ((!query && !hasAttachments) || streaming.value) return
    const isNewConversation = !conversationId.value
    error.value = ''
    streaming.value = true
    taskId = ''

    // 必须 reactive：applyChatStreamEvent 直接修改该对象；若用普通对象，
    // 修改绕过 ref 的 reactive proxy，流式期间的 thoughts/answer 不会触发渲染
    // （实测：进行中 cards=0、完成后 reload 历史才显示）。
    const item: WidgetMessage = reactive({
      id: '',
      conversation_id: conversationId.value,
      query,
      image_urls: [...imageUrls],
      audio_urls: [...(attachments.audio_urls || [])],
      video_urls: [...(attachments.video_urls || [])],
      file_urls: [...(attachments.file_urls || [])],
      answer: '',
      answer_parts: [],
      artifacts: [],
      agent_thoughts: [],
      latency: 0,
      total_token_count: 0,
      loading: true,
      render_id: createChatRenderId('widget'),
    })
    streamingMessage.value = item

    let state: StreamState = {
      position: 0,
      message_id: '',
      task_id: '',
      conversation_id: conversationId.value,
      billingEvents: [],
    }
    const controller = new AbortController()
    abortController = controller

    try {
      await handleAssistantAgentChat(
        query,
        imageUrls,
        conversationId.value,
        (event) => {
          // 组件侧兜底先行：progress 必须进入卡片数据（见 ensureProgressThought 注释），
          // 不依赖 apply 内部行为（两者失败互不影响）
          if (String((event as { event?: string }).event || '') === 'agent_progress') {
            try {
              ensureProgressThought(
                item as unknown as { agent_thoughts?: Record<string, unknown>[] },
                ((event as { data?: Record<string, unknown> }).data || {}) as Record<string, unknown>,
              )
            } catch {
              // 兜底失败不影响主流程
            }
          }
          let result
          try {
            result = applyChatStreamEvent(item as never, event as never, state)
          } catch (err) {
            console.error('[widget-chat] applyChatStreamEvent failed', err)
            return
          }
          state = result.state
          if (state.message_id && !item.id) item.id = state.message_id
          if (state.task_id && !taskId) taskId = state.task_id
          if (state.conversation_id && state.conversation_id !== conversationId.value) {
            // 首轮由服务端建会话：记住 id，下一句直接续同一会话
            conversationId.value = state.conversation_id
            item.conversation_id = state.conversation_id
          }
          if (String((event as { event?: string }).event || '') === QueueEvent.agentEnd) {
            item.loading = false
          }
        },
        controller.signal,
        // 只有新会话携带本机默认；已有会话不传（缺省=保持服务端绑定），
        // 避免续聊云端会话时被静默改绑到设备。
        isNewConversation ? deviceId : undefined,
        isNewConversation,
        attachments,
      )
    } catch (err) {
      item.loading = false
      error.value = 'failed'
      throw err
    } finally {
      streaming.value = false
      abortController = null
      // 本轮结束（含用户停止）：重新拉一次消息级消耗，让卡片显示实扣值
      if (conversationId.value) void loadCredits(conversationId.value)
    }
  }

  const stop = async () => {
    abortController?.abort()
    abortController = null
    streaming.value = false
    if (streamingMessage.value) {
      streamingMessage.value.loading = false
      // 终态标记：消息停在半句时用户需要知道是被停止，而不是「已完成/出错」（I-014）
      streamingMessage.value.stopped = true
    }
    // run 级停止是可靠路径（服务端把 cancel_requested 置位，执行线程据此收口）；
    // taskId 可能为空（agent_start 帧未采纳时），此时按会话探测活跃 run 兜底——
    // 实测：只依赖旧 message 级 stop 时 run 仍 running、cancel_requested=False。
    const cid = String(conversationId.value || '').trim()
    if (cid) {
      try {
        const resp = await getConversationActiveRun(cid)
        const activeRunId = resp.data?.run?.run_id
        if (activeRunId) await stopChatRun(String(activeRunId), { pauseQueue: false })
      } catch {
        /* 探测/停止失败时继续尝试 message 级停止 */
      }
    }
    if (taskId) {
      try {
        await handleStopAssistantAgentChat(taskId)
      } catch {
        /* 停止失败不阻断 UI */
      }
    }
  }

  return {
    conversationId,
    chatLoading,
    historyLoading,
    displayMessages,
    streaming,
    error,
    loadHistory,
    messageCreditsById,
    sessionCredits,
    reset,
    send,
    stop,
  }
}

/** 滚动容器贴底（组件对话/会话切换后调用）。 */
export const scrollToBottom = async (el: HTMLElement | null) => {
  await nextTick()
  if (el) el.scrollTop = el.scrollHeight
}
