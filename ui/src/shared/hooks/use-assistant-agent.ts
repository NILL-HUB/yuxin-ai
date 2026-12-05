import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { getDesktopDeviceId } from '@/shared/config'
import {
  assistantAgentChat,
  assistantAgentGenerateIntroduction,
  deleteAssistantAgentConversation,
  getAssistantAgentCapabilities,
  getAssistantAgentConversations,
  getAssistantAgentMessagesWithPage,
  stopAssistantAgentChat,
} from '@/shared/services/assistant-agent'
import type {
  GetAssistantAgentCapabilitiesResponse,
  GetAssistantAgentConversationsResponse,
  GetAssistantAgentMessagesWithPageResponse,
} from '@/shared/models/assistant-agent'
import { mergeChatHistoryMessages } from '@/shared/views/chat-stream'
import { Message } from '@arco-design/web-vue'
export const useAssistantAgentChat = () => {
  // 1.定义自定义hooks所需数据
  // 并发轮次计数：用户可以在上一轮仍在后台执行时切到新会话继续提问（见 HomeView 的
  // 轮次隔离），用计数而非布尔，避免旧轮次结束把新轮次的 loading 提前清掉。
  const activeRequestCount = ref(0)
  const loading = computed(() => activeRequestCount.value > 0)
  const route = useRoute()

  // 2.定义辅助Agent会话处理器
  //
  // 第 8 个参数起改用 options 对象（2026-12-04）：位置参数已经到 7 个，
  // 再加附件会变成「第 9 个布尔是什么」的维护灾难。新参数一律走 options，
  // 原位置参数保持兼容（既有调用方无需改动）。
  const handleAssistantAgentChat = async (
    query: string,
    image_urls: string[] = [],
    conversation_id: string = '',
    onData: (event_response: Record<string, unknown>) => void,
    signal?: AbortSignal,
    execution_device_id?: string,
    new_conversation: boolean = false,
    attachments: { audio_urls?: string[]; video_urls?: string[]; file_urls?: string[] } = {},
  ) => {
    // 会话级设备绑定：
    // - 显式 override（HomeView 的位置选择器）优先，空串=切回云端/解绑；
    // - 设备列表页 `/home?device_id=…` 其次；
    // - 新建会话（conversation_id 为空）在桌面客户端默认本机；
    // - 已有会话未显式指定时**不发 device_id**（缺省=保持服务端绑定），
    //   避免桌面端续聊云端会话时静默改成设备、也避免 UI 尚未加载完时误绑。
    const rawDeviceId = route.query.device_id
    const deviceId =
      execution_device_id !== undefined
        ? execution_device_id
        : typeof rawDeviceId === 'string'
          ? rawDeviceId
          : !conversation_id && getDesktopDeviceId() !== ''
            ? getDesktopDeviceId()
            : undefined
    try {
      activeRequestCount.value += 1
      await assistantAgentChat(
        query,
        image_urls,
        conversation_id,
        onData,
        deviceId,
        signal,
        new_conversation,
        attachments,
      )
    } catch (err) {
      // 业务错误必须让用户看到（2026-12-05 审计补）。
      //
      // 后端对主入口的失败返回 **JSON 而非 SSE**：429 并发超限（带可读排队
      // 位次）、503 队列不可用、400 校验失败。`ssePost` 现在会把这些抛成
      // RequestError，但若这里只留 `finally`，抛出的错误会变成未捕获 rejection
      // —— 用户仍然只看到空消息。
      //
      // 用户主动中断（AbortError）不提示：那是正常操作。
      const aborted =
        (err as { name?: string })?.name === 'AbortError'
        || (err as { name?: string })?.name === 'CanceledError'
      if (!aborted) {
        const text = String((err as { message?: string })?.message || '').trim()
        if (text) Message.error(text)
      }
      throw err
    } finally {
      activeRequestCount.value = Math.max(activeRequestCount.value - 1, 0)
    }
  }

  return { loading, handleAssistantAgentChat }
}

export const useGenerateAssistantAgentIntroduction = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)

  // 2.定义个性化介绍生成处理器
  const handleGenerateAssistantAgentIntroduction = async (
    onData: (event_response: Record<string, unknown>) => void,
    signal?: AbortSignal,
  ) => {
    try {
      loading.value = true
      await assistantAgentGenerateIntroduction(onData, signal)
    } finally {
      loading.value = false
    }
  }

  return { loading, handleGenerateAssistantAgentIntroduction }
}

export const useGetAssistantAgentCapabilities = () => {
  const loading = ref(false)
  const capabilities = ref<GetAssistantAgentCapabilitiesResponse['data']['capabilities']>(
    {} as GetAssistantAgentCapabilitiesResponse['data']['capabilities'],
  )

  const loadAssistantAgentCapabilities = async () => {
    try {
      loading.value = true
      const resp = await getAssistantAgentCapabilities()
      capabilities.value = resp.data?.capabilities || {}
    } finally {
      loading.value = false
    }
  }

  return { loading, capabilities, loadAssistantAgentCapabilities }
}

export const useStopAssistantAgentChat = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)

  // 2.定义停止辅助Agent会话处理器
  const handleStopAssistantAgentChat = async (task_id: string) => {
    try {
      loading.value = true
      await stopAssistantAgentChat(task_id)
    } finally {
      loading.value = false
    }
  }

  return { loading, handleStopAssistantAgentChat }
}

export const useGetAssistantAgentMessagesWithPage = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)
  type AssistantAgentMessage = GetAssistantAgentMessagesWithPageResponse['data']['list'][number] & {
    render_id: string
  }
  const messages = ref<AssistantAgentMessage[]>([])
  const created_at = ref(0)
  const defaultPaginator = {
    current_page: 1,
    page_size: 20,
    total_page: 0,
    total_record: 0,
  }
  const paginator = ref({ ...defaultPaginator })

  // 2.定义加载数据函数
  const loadAssistantAgentMessages = async (
    init: boolean = false,
    conversation_id: string = '',
  ) => {
    // 2.1 判断是否是初始化，如果是则先初始化分页器
    if (init) {
      paginator.value = { ...defaultPaginator }
      created_at.value = 0
    } else if (paginator.value.current_page > paginator.value.total_page) {
      return
    }

    // 2.2 加载更多数据
    try {
      loading.value = true
      const resp = await getAssistantAgentMessagesWithPage({
        current_page: paginator.value.current_page,
        page_size: paginator.value.page_size,
        created_at: created_at.value,
        conversation_id,
      })
      const data = resp.data

      // 2.3 更新分页器
      paginator.value = data.paginator

      // 2.4 判断是否存在更多数据
      if (paginator.value.current_page <= paginator.value.total_page) {
        paginator.value.current_page += 1
      }

      // 2.5 追加或者覆盖数据
      if (init) {
        messages.value = mergeChatHistoryMessages(data.list, 'assistant-agent-history')
        // Keep a stable snapshot cursor so later page loads continue the same slice.
        created_at.value = messages.value[0]?.created_at ?? 0
      } else {
        messages.value = mergeChatHistoryMessages(
          [...messages.value, ...data.list],
          'assistant-agent-history',
        )
      }
    } finally {
      loading.value = false
    }
  }

  return { loading, messages, paginator, loadAssistantAgentMessages }
}

export const useGetAssistantAgentConversations = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)
  const conversations = ref<GetAssistantAgentConversationsResponse['data']>([])

  // 2.定义加载辅助Agent最近会话列表函数
  const loadAssistantAgentConversations = async (limit: number = 20) => {
    try {
      loading.value = true
      const resp = await getAssistantAgentConversations(limit)
      conversations.value = resp.data || []
    } finally {
      loading.value = false
    }
  }

  return { loading, conversations, loadAssistantAgentConversations }
}

export const useDeleteAssistantAgentConversation = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)

  // 2.定义删除调试会话处理器
  const handleDeleteAssistantAgentConversation = async (
    options: { showSuccess?: boolean } = {},
  ) => {
    try {
      loading.value = true
      const resp = await deleteAssistantAgentConversation()
      if (options.showSuccess !== false) {
        Message.success(resp.message)
      }
    } finally {
      loading.value = false
    }
  }

  return { loading, handleDeleteAssistantAgentConversation }
}
