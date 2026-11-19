import { ref } from 'vue'
import type {
  GetConversationMessagesWithPageResponse,
  GetRecentConversationsResponse,
} from '@/shared/models/conversation'
import { mergeChatHistoryMessages } from '@/shared/views/chat-stream'
import {
  batchDeleteConversations,
  deleteConversation,
  deleteMessage,
  getRecentConversations,
  getConversationMessages,
  getConversationName,
  updateConversationIsPinned,
  updateConversationName,
} from '@/shared/services/conversation'
import { Message } from '@arco-design/web-vue'
export const useGetConversationMessagesWithPage = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)
  type ConversationMessage = GetConversationMessagesWithPageResponse['data']['list'][number] & {
    render_id: string
  }
  const messages = ref<ConversationMessage[]>([])
  const created_at = ref(0)
  const defaultPaginator = {
    current_page: 1,
    page_size: 5,
    total_page: 0,
    total_record: 0,
  }
  const paginator = ref({ ...defaultPaginator })

  // 2.定义加载数据函数
  const loadConversationMessagesWithPage = async (
    conversation_id: string,
    init: boolean = false,
  ) => {
    // 2.1 判断是否为初始化，如果是则先初始化分页器
    if (init) {
      paginator.value = { ...defaultPaginator }
      created_at.value = 0
    } else if (paginator.value.current_page > paginator.value.total_page) {
      return
    }

    // 2.2 加载更多数据
    try {
      loading.value = true
      const resp = await getConversationMessages(conversation_id, {
        current_page: paginator.value.current_page,
        page_size: paginator.value.page_size,
        created_at: created_at.value,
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
        messages.value = mergeChatHistoryMessages(data.list, 'conversation-history')
        // Keep a stable snapshot cursor so later page loads continue the same slice.
        created_at.value = messages.value[0]?.created_at ?? 0
      } else {
        messages.value = mergeChatHistoryMessages(
          [...messages.value, ...data.list],
          'conversation-history',
        )
      }
    } finally {
      loading.value = false
    }
  }

  return { loading, messages, paginator, loadConversationMessagesWithPage }
}

export const useDeleteConversation = () => {
  const deleteTarget = ref<{ id: string; name: string; callback?: () => void } | null>(null)
  const deleteLoading = ref(false)

  const handleDeleteConversation = (conversation_id: string, success_callback?: () => void, name = '') => {
    deleteTarget.value = { id: conversation_id, name, callback: success_callback }
  }

  const confirmDeleteConversation = async (retentionDays: number) => {
    const target = deleteTarget.value
    if (!target) return
    deleteLoading.value = true
    try {
      const resp = await deleteConversation(target.id, retentionDays)
      Message.success(resp.message)
      deleteTarget.value = null
      if (target.callback) target.callback()
    } finally {
      deleteLoading.value = false
    }
  }

  return {
    deleteTarget,
    deleteLoading,
    handleDeleteConversation,
    confirmDeleteConversation,
  }
}

/** 批量删除会话（入回收站；返回 deleted_count / failed_ids，由调用方决定提示文案）。 */
export const useBatchDeleteConversations = () => {
  const loading = ref(false)

  const handleBatchDeleteConversations = async (
    conversation_ids: string[],
    retentionDays?: number,
  ) => {
    loading.value = true
    try {
      return await batchDeleteConversations(conversation_ids, retentionDays)
    } finally {
      loading.value = false
    }
  }

  return { loading, handleBatchDeleteConversations }
}

export const useDeleteMessage = () => {  // 1.定义hooks所需数据
  const loading = ref(false)

  // 2.定义删除消息处理器
  const handleDeleteMessage = async (conversation_id: string, message_id: string) => {
    try {
      loading.value = true
      await deleteMessage(conversation_id, message_id)
    } finally {
      loading.value = false
    }
  }

  return { loading, handleDeleteMessage }
}

export const useGetConversationName = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)
  const name = ref<string>('')

  // 2.定义加载数据处理器
  const loadConversationName = async (conversation_id: string) => {
    try {
      loading.value = true
      const resp = await getConversationName(conversation_id)
      name.value = resp.data.name
    } finally {
      loading.value = false
    }
  }

  return { loading, name, loadConversationName }
}

export const useUpdateConversationName = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)

  // 2.定义更新会话名字处理器
  const handleUpdateConversationName = async (conversation_id: string, name: string) => {
    try {
      loading.value = true
      const resp = await updateConversationName(conversation_id, name)
      Message.success(resp.message)
    } finally {
      loading.value = false
    }
  }

  return { loading, handleUpdateConversationName }
}

export const useUpdateConversationIsPinned = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)

  // 2.定义更新置顶状态处理器
  const handleUpdateConversationIsPinned = async (
    conversation_id: string,
    is_pinned: boolean = false,
    success_callback?: () => void,
  ) => {
    try {
      loading.value = true
      const resp = await updateConversationIsPinned(conversation_id, is_pinned)
      Message.success(resp.message)
      if (success_callback) success_callback()
    } finally {
      loading.value = false
    }
  }

  return { loading, handleUpdateConversationIsPinned }
}

export const useGetRecentConversations = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)
  const conversations = ref<GetRecentConversationsResponse['data']>([])

  // 2.定义加载最近会话列表处理器
  const loadRecentConversations = async (limit: number = 20) => {
    try {
      loading.value = true
      const resp = await getRecentConversations(limit)
      const data = resp.data || []
      // 直接赋值，不做任何转换
      conversations.value = data
      console.log('Loaded conversations:', conversations.value)
      if (conversations.value.length > 0) {
        console.log('First conversation:', conversations.value[0])
        console.log('human_message:', conversations.value[0].human_message)
        console.log('ai_message:', conversations.value[0].ai_message)
      }
    } finally {
      loading.value = false
    }
  }

  return { loading, conversations, loadRecentConversations }
}
