import { get, post } from '@/shared/utils/request'
import type { RecentConversation } from '@/shared/models/conversation'
import type { BaseResponse } from '@/shared/models/base'

export type SearchMatchField = 'name' | 'app_name' | 'agent_name' | 'human_message' | 'ai_message'

export interface SearchConversation extends RecentConversation {
  human_message: string
  ai_message: string
  matched_fields: SearchMatchField[]
}

export async function searchConversations(query: string, limit: number = 50) {
  return get<BaseResponse<SearchConversation[]>>('/conversations/search', {
    params: {
      query,
      limit,
    },
  })
}

export async function updateConversationName(conversationId: string, name: string) {
  return post(`/conversations/${conversationId}/name`, {
    body: { name },
  })
}
