import { get } from '@/utils/request'
import {
  type GetApiToolProviderResponse,
  type GetApiToolProvidersWithPageResponse,
  type GetApiToolResponse,
} from '@/models/api-tool'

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

export const getApiToolProvider = (provider_id: string) => {
  return get<GetApiToolProviderResponse>(`/api-tools/${provider_id}`)
}

// 获取API工具详情信息
export const getApiTool = (provider_id: string, tool_name: string) => {
  return get<GetApiToolResponse>(`/api-tools/${provider_id}/tools/${tool_name}`)
}

