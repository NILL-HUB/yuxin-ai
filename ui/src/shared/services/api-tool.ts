import { get } from '@/shared/utils/request'
import {
  type GetApiToolProvidersWithPageResponse,
  type GetApiToolResponse,
} from '@/shared/models/api-tool'

// 获取自定义API列表分页数据
export const getApiToolProvidersWithPage = (
  current_page: number = 1,
  page_size: number = 20,
  search_word: string = '',
) => {
  return get<GetApiToolProvidersWithPageResponse>('/api-tools', {
    params: { current_page, page_size, search_word },
  })
}

export const getApiTool = (provider_id: string, tool_name: string) => {
  return get<GetApiToolResponse>(`/api-tools/${provider_id}/tools/${tool_name}`)
}

