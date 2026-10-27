import { type BaseResponse } from '@/shared/models/base'

export type StorageUsageCloud = {
  file_center_bytes: number
  file_center_count: number
  knowledge_bytes: number
  knowledge_count: number
  /** 回收站留存中仍占用云端配额的字节（彻底删除可立即释放） */
  recycle_bytes: number
  other_bytes: number
  unaccounted_bytes: number
}

export type StorageUsageLocal = {
  device_id: string
  available: boolean
  knowledge_bytes: number
  knowledge_count: number
  other_bytes: number
}

// 用户端存储用量概览（云端配额 + 本机磁盘拆分）。
// cloud/local 为新增字段，旧调用方只读顶层 4 个字段仍然兼容。
export type StorageUsage = {
  total_bytes: number
  used_bytes: number
  remaining_bytes: number
  usage_percent: number
  cloud?: StorageUsageCloud
  local?: StorageUsageLocal
}

// 接口响应：返回完整信封，调用方需按 resp.data 取值
export type GetStorageUsageResponse = BaseResponse<StorageUsage>

// 按知识库拆分：cloud_bytes 是真正计入配额的“独占”部分；
// shared_bytes 是也被该库引用、但已计入文件中心/其他库的部分（仅展示）。
export type StorageKnowledgeBaseUsageItem = {
  id: string
  name: string
  storage_location: string
  cloud_bytes: number
  cloud_file_count: number
  shared_bytes: number
  shared_file_count: number
  local_bytes: number
  local_file_count: number
}

export type StorageKnowledgeBaseUsageData = {
  items: StorageKnowledgeBaseUsageItem[]
  total: number
  page: number
  page_size: number
  total_pages: number
  total_record: number
  attribution_rule: string
}

export type GetStorageKnowledgeBaseUsageResponse =
  BaseResponse<StorageKnowledgeBaseUsageData>