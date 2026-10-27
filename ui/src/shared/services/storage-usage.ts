import { get } from '@/shared/utils/request'
import {
  type GetStorageKnowledgeBaseUsageResponse,
  type GetStorageUsageResponse,
} from '@/shared/models/storage-usage'

// 获取用户端存储用量概览（供知识库详情页用量面板）
export const getStorageUsage = (): Promise<GetStorageUsageResponse> => {
  return get<GetStorageUsageResponse>('/space/storage/usage')
}

// 按知识库拆分存储占用（用量卡片 drill-down）
export const listStorageKnowledgeBases = (params: {
  page?: number
  page_size?: number
  search_word?: string
} = {}): Promise<GetStorageKnowledgeBaseUsageResponse> => {
  return get<GetStorageKnowledgeBaseUsageResponse>('/space/storage/knowledge-bases', {
    params,
  })
}

// 扩容入口：跳转会员中心
export const resolveUpgradeUrl = (): string => '/membership'