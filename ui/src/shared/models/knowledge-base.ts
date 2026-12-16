import { type BasePaginatorResponse, type BaseResponse } from '@/shared/models/base'

// 知识库板块类型：决定该库允许上传的媒体类型（服务端硬约束）
export type KnowledgeBaseType = 'document' | 'image' | 'video' | 'audio' | 'mixed'

// 分区模式：不分区 / 按月分区 / 按日分区 / 自定义分区
export type PartitionMode = 'none' | 'date_month' | 'date_day' | 'custom'

// 获取用户端知识库分页列表接口响应结构
export type GetKnowledgeBasesWithPageResponse = BasePaginatorResponse<{
  id: string
  name: string
  icon: string
  description: string
  document_count: number
  character_count: number
  creator_name: string
  creator_avatar: string
  base_type?: string
  partition_mode?: string
  /** 存储位置：cloud=云端 / local=本机（用户电脑，需桌面客户端在线） */
  storage_location?: string
  /** 本机库自定义存储根目录（空=桌面端默认目录） */
  local_root?: string
  embedding_model_id?: string
  tags?: Array<{ id: string; name: string }>
  created_from?: string
  enabled?: boolean
  system_managed?: boolean
  auto_collect_artifacts?: boolean
  updated_at: number
  created_at: number
}>

// 新增知识库请求结构
// embedding_model_id 由后端自动选择（维度优先+健康度），用户不能自选
export type CreateKnowledgeBaseRequest = {
  name: string
  icon: string
  description: string
  base_type?: KnowledgeBaseType
  partition_mode?: PartitionMode
  /** 存储位置（缺省 cloud）：local=内容存本机（需桌面客户端在线） */
  storage_location?: 'cloud' | 'local'
  /** 本机库自定义存储目录（空=桌面端默认目录；仅创建、仅本机库） */
  local_root?: string
}

// 更新知识库请求结构
// embedding_model_id 不允许用户端修改，避免维度错位导致整个知识库向量失效
export type UpdateKnowledgeBaseRequest = {
  name: string
  icon: string
  description: string
  /** 存储位置可建后切换：只影响后续新内容落点，不搬动已有文件 */
  storage_location?: 'cloud' | 'local'
  /** 是否参与小钰检索 */
  enabled?: boolean
  /** 「我的资产」自动收录小钰产物 */
  auto_collect_artifacts?: boolean
}

// 获取知识库详情响应结构
export type GetKnowledgeBaseResponse = BaseResponse<{
  id: string
  icon: string
  name: string
  description: string
  document_count: number
  character_count: number
  base_type?: string
  partition_mode?: string
  /** 存储位置：cloud=云端 / local=本机（用户电脑，需桌面客户端在线） */
  storage_location?: string
  /** 本机库自定义存储根目录（空=桌面端默认目录） */
  local_root?: string
  embedding_model_id?: string
  tags?: Array<{ id: string; name: string }>
  created_from?: string
  enabled?: boolean
  system_managed?: boolean
  auto_collect_artifacts?: boolean
  updated_at: number
  created_at: number
}>

// 知识库分区节点（两级树）
export type KnowledgePartition = {
  id: string
  name: string
  partition_key: string
  parent_id: string
  description: string
  sort_order: number
}

// 获取知识库分区列表响应结构
export type GetKnowledgePartitionsResponse = BaseResponse<KnowledgePartition[]>

// 获取指定知识库文档列表分页请求结构
export type GetKnowledgeDocumentsWithPageRequest = {
  current_page: number
  page_size: number
  search_word: string
  /** 按分区过滤：传分区 UUID（可选），不传则返回全部素材 */
  partition_id?: string
  /** 按处理状态过滤（可选）：waiting/parsing/splitting/indexing/completed/error */
  status?: string
  /** 按媒体类型过滤（可选）：document/image/video/audio */
  media_type?: string
  /** 按图片组过滤（可选）：传图片组 UUID */
  image_group_id?: string
}

// 获取指定知识库文档分页列表响应结构
export type GetKnowledgeDocumentsWithPageResponse = BasePaginatorResponse<{
  id: string
  name: string
  media_type?: string
  content_type?: string
  upload_file_id?: string
  source_type?: string
  source_entry_id?: string
  source_outdated?: boolean
  source_latest_upload_file_id?: string
  parse_profile?: Record<string, unknown>
  frame_url?: string
  playback_url?: string
  character_count: number
  status: string
  error: string
  updated_at: number
  created_at: number
}>

// 获取指定文档详情响应结构
export type GetKnowledgeDocumentResponse = BaseResponse<{
  id: string
  knowledge_base_id: string
  name: string
  media_type?: string
  content_type?: string
  upload_file_id?: string
  source_type?: string
  source_entry_id?: string
  source_outdated?: boolean
  source_latest_upload_file_id?: string
  parse_profile?: Record<string, unknown>
  frame_url?: string
  playback_url?: string
  segment_count: number
  character_count: number
  status: string
  error: string
  updated_at: number
  created_at: number
}>

// 知识库召回测试请求结构
export type HitRequest = {
  retrieval_strategy: string
  k: number
  query: string
  score: number
}

// 知识库召回测试响应结构
export type HitResponse = BaseResponse<
  Array<{
    id: string
    document: {
      id: string
      name: string
      extension: string
      mime_type: string
    }
    knowledge_base_id: string
    score: number
    position: number
    content: string
    keywords: string[]
    character_count: number
    token_count: number
    hit_count: number
    enabled: boolean
    disabled_at: number
    status: string
    error: string
    updated_at: number
    created_at: number
  }>
>

// 获取指定文档的片段列表请求结构
export type GetKnowledgeSegmentsWithPageRequest = {
  current_page: number
  page_size: number
  search_word: string
}

// 获取指定文档的片段列表响应结构
export type GetKnowledgeSegmentsWithPageResponse = BasePaginatorResponse<{
  id: string
  knowledge_base_id: string
  knowledge_document_id: string
  position: number
  content: string
  keywords: string[]
  character_count: number
  token_count: number
  hit_count: number
  enabled: boolean
  status: string
  frame_url?: string
  start_sec?: number
  end_sec?: number
  source?: string
  speech_text?: string
  speaker?: string
  speaker_index?: number | null
  ocr_blocks?: Array<{
    text: string
    score?: number
    box?: number[]
    box_norm?: number[]
  }>
  ocr_text?: string
  image_width?: number
  image_height?: number
  updated_at: number
  created_at: number
}>

// 修改文档片段请求结构（可同时更新启用状态与内容）
export type UpdateKnowledgeSegmentRequest = {
  enabled?: boolean
  content?: string
}

// 时间线编排中的单个片段引用（成片编辑器提交）
export type ReassembleClip = {
  document_id: string
  segment_index: number
}

// 按时间线编排重建视频的请求结构（成片编辑器提交）
export type ReassembleRequest = {
  clips: ReassembleClip[]
  name?: string
}

// 知识库图片组（多图关联）
export type KnowledgeImageGroup = {
  id: string
  name: string
  description?: string
  cover_document_id?: string
  item_count?: number
}

export type KnowledgeImageGroupItem = {
  item_id: string
  document_id: string
  name: string
  caption?: string
  sort_order?: number
  is_cover?: boolean
  media_type?: string
}

export type GetKnowledgeImageGroupsResponse = BaseResponse<KnowledgeImageGroup[]>
export type GetDocumentImageGroupsResponse = BaseResponse<
  Array<{ id: string; name: string; item_count?: number }>
>
export type GetKnowledgeImageGroupItemsResponse = BaseResponse<KnowledgeImageGroupItem[]>
