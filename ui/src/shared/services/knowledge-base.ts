import { get, post } from '@/shared/utils/request'
import { type BaseResponse } from '@/shared/models/base'
import {
  type CreateKnowledgeBaseRequest,
  type GetDocumentImageGroupsResponse,
  type GetKnowledgeBaseResponse,
  type GetKnowledgeImageGroupItemsResponse,
  type GetKnowledgeImageGroupsResponse,
  type GetKnowledgeBasesWithPageResponse,
  type GetKnowledgeDocumentResponse,
  type GetKnowledgeDocumentsWithPageRequest,
  type GetKnowledgeDocumentsWithPageResponse,
  type GetKnowledgePartitionsResponse,
  type GetKnowledgeSegmentsWithPageRequest,
  type GetKnowledgeSegmentsWithPageResponse,
  type HitRequest,
  type HitResponse,
  type ReassembleRequest,
  type UpdateKnowledgeBaseRequest,
  type UpdateKnowledgeSegmentRequest,
} from '@/shared/models/knowledge-base'

// 上传文档到知识库（单文件上传，后端自动完成解析与索引）
export const uploadKnowledgeDocument = (
  knowledge_base_id: string,
  file: File,
  partitionId?: string,
) => {
  const formData = new FormData()
  formData.append('file', file)
  if (partitionId) formData.append('partition_id', partitionId)
  return post<BaseResponse<Record<string, unknown>>>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/upload`,
    {
      body: formData,
    },
  )
}

// 桌面端本机导入：登记已复制到库根目录的文件（不上传云端、不计配额）
export const importLocalKnowledgeDocuments = (
  knowledge_base_id: string,
  paths: string[],
  partitionId?: string,
) => {
  return post<BaseResponse<{ count: number; documents: Array<{ id: string; name: string }> }>>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/local-import`,
    { body: { paths, partition_id: partitionId || undefined } },
  )
}

// 获取用户端知识库分页列表数据
export const getKnowledgeBasesWithPage = (
  current_page: number = 1,
  page_size: number = 20,
  search_word: string = '',
) => {
  return get<GetKnowledgeBasesWithPageResponse>(`/space/knowledge-bases`, {
    params: { current_page, page_size, search_word },
  })
}

// 新增用户端知识库
export const createKnowledgeBase = (req: CreateKnowledgeBaseRequest) => {
  return post<BaseResponse<Record<string, unknown>>>(`/space/knowledge-bases`, {
    body: req,
  })
}

// 更新用户端知识库
export const updateKnowledgeBase = (
  knowledge_base_id: string,
  req: UpdateKnowledgeBaseRequest,
) => {
  return post<BaseResponse<Record<string, unknown>>>(`/space/knowledge-bases/${knowledge_base_id}`, {
    body: req,
  })
}

// 「我的资产」回填文件中心历史产物
export const backfillMyAssets = (knowledge_base_id: string) => {
  return post<
    BaseResponse<{
      scanned: number
      created: number
      skipped: number
      missing_source: number
    }>
  >(`/space/knowledge-bases/${knowledge_base_id}/backfill-artifacts`, { body: {} })
}

// 删除用户端知识库（进入回收站，可指定留存天数）
export const deleteKnowledgeBase = (knowledge_base_id: string, retentionDays?: number) => {
  return post<BaseResponse<Record<string, unknown>>>(`/space/knowledge-bases/${knowledge_base_id}/delete`, {
    body: { retention_days: retentionDays },
  })
}

// 获取用户端知识库详情
export const getKnowledgeBase = (knowledge_base_id: string) => {
  return get<GetKnowledgeBaseResponse>(`/space/knowledge-bases/${knowledge_base_id}`)
}

// 获取知识库分区列表（两级树，供详情页分区导航）
export const getPartitions = (knowledge_base_id: string) => {
  return get<GetKnowledgePartitionsResponse>(
    `/space/knowledge-bases/${knowledge_base_id}/partitions`,
  )
}

// 创建分区（两级树，parent_id 可选）
export const createPartition = (
  knowledge_base_id: string,
  payload: { name: string; partition_key?: string; parent_id?: string; description?: string },
) => {
  return post<BaseResponse<{ id: string; name: string }>>(
    `/space/knowledge-bases/${knowledge_base_id}/partitions`,
    { body: payload },
  )
}

// 删除分区（仅空分区可删；有子分区或素材会被服务端拒绝）
export const deletePartition = (knowledge_base_id: string, partition_id: string) => {
  return post<BaseResponse<{ deleted: boolean }>>(
    `/space/knowledge-bases/${knowledge_base_id}/partitions/${partition_id}/delete`,
  )
}

// 更新素材名称/所属分区
export const updateKnowledgeDocument = (
  knowledge_base_id: string,
  document_id: string,
  payload: { name?: string; partition_id?: string | null },
) => {
  return post<BaseResponse<{ id: string; name: string; partition_id: string | null }>>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}/update`,
    { body: payload },
  )
}

// 列出当前账号可用标签（素材打标选择器）
export const listKnowledgeTags = () => {
  return get<BaseResponse<Array<{ id: string; name: string }>>>(
    `/space/knowledge-bases/tags`,
  )
}

// 创建当前账号自定义标签（同名幂等）
export const createKnowledgeTag = (name: string) => {
  return post<BaseResponse<{ id: string; name: string }>>(
    `/space/knowledge-bases/tags`,
    { body: { name } },
  )
}

// 列出素材标签
export const listDocumentTags = (
  knowledge_base_id: string,
  document_id: string,
) => {
  return get<BaseResponse<Array<{ id: string; name: string }>>>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}/tags`,
  )
}

// 为素材打标签
export const attachDocumentTag = (
  knowledge_base_id: string,
  document_id: string,
  tag_id: string,
) => {
  return post<BaseResponse<{ id: string }>>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}/tags`,
    { body: { tag_id } },
  )
}

// 移除素材标签
export const detachDocumentTag = (
  knowledge_base_id: string,
  document_id: string,
  tag_id: string,
) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}/tags/${tag_id}/delete`,
  )
}

// 列出知识库板块级标签
export const listKnowledgeBaseTags = (knowledge_base_id: string) => {
  return get<BaseResponse<Array<{ id: string; name: string }>>>(
    `/space/knowledge-bases/${knowledge_base_id}/tags`,
  )
}

// 为知识库板块打标签
export const attachKnowledgeBaseTag = (knowledge_base_id: string, tag_id: string) => {
  return post<BaseResponse<{ id: string }>>(
    `/space/knowledge-bases/${knowledge_base_id}/tags`,
    { body: { tag_id } },
  )
}

// 移除知识库板块标签
export const detachKnowledgeBaseTag = (knowledge_base_id: string, tag_id: string) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/space/knowledge-bases/${knowledge_base_id}/tags/${tag_id}/delete`,
  )
}

// 自动打标建议：从当前账号已有标签中推荐（apply=true 直接添加）
export const suggestKnowledgeDocumentTags = (
  knowledge_base_id: string,
  document_id: string,
  apply = false,
) => {
  return post<
    BaseResponse<{
      suggestions: Array<{ id: string; name: string }>
      applied: Array<{ id: string; tag_id?: string; name?: string }>
    }>
  >(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}/tags/suggest`,
    { body: { apply } },
  )
}

// 列出知识库图片组
export const listKnowledgeImageGroups = (knowledge_base_id: string) => {
  return get<GetKnowledgeImageGroupsResponse>(
    `/space/knowledge-bases/${knowledge_base_id}/image-groups`,
  )
}

// 创建知识库图片组（可同时加入图片素材）
export const createKnowledgeImageGroup = (
  knowledge_base_id: string,
  payload: { name: string; description?: string; document_ids?: string[] },
) => {
  return post<BaseResponse<{ id: string; name: string; item_count?: number }>>(
    `/space/knowledge-bases/${knowledge_base_id}/image-groups`,
    { body: payload },
  )
}

// 更新知识库图片组
export const updateKnowledgeImageGroup = (
  knowledge_base_id: string,
  group_id: string,
  payload: { name?: string; description?: string; cover_document_id?: string },
) => {
  return post<BaseResponse<{ id: string; name: string }>>(
    `/space/knowledge-bases/${knowledge_base_id}/image-groups/${group_id}`,
    { body: payload },
  )
}

// 删除知识库图片组（不删除组内图片）
export const deleteKnowledgeImageGroup = (
  knowledge_base_id: string,
  group_id: string,
) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/space/knowledge-bases/${knowledge_base_id}/image-groups/${group_id}/delete`,
  )
}

// 列出图片组内素材
export const listKnowledgeImageGroupItems = (
  knowledge_base_id: string,
  group_id: string,
) => {
  return get<GetKnowledgeImageGroupItemsResponse>(
    `/space/knowledge-bases/${knowledge_base_id}/image-groups/${group_id}/items`,
  )
}

// 把图片素材加入图片组
export const addKnowledgeImageGroupItem = (
  knowledge_base_id: string,
  group_id: string,
  document_id: string,
  caption = '',
) => {
  return post<BaseResponse<{ id: string; document_id: string }>>(
    `/space/knowledge-bases/${knowledge_base_id}/image-groups/${group_id}/items`,
    { body: { document_id, caption } },
  )
}

// 把图片素材移出图片组
export const removeKnowledgeImageGroupItem = (
  knowledge_base_id: string,
  group_id: string,
  document_id: string,
) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/space/knowledge-bases/${knowledge_base_id}/image-groups/${group_id}/items/${document_id}/delete`,
  )
}

// 列出素材所属图片组
export const listDocumentImageGroups = (
  knowledge_base_id: string,
  document_id: string,
) => {
  return get<GetDocumentImageGroupsResponse>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}/image-groups`,
  )
}

// 知识库召回测试
export const hitKnowledgeBase = (knowledge_base_id: string, req: HitRequest) => {
  return post<HitResponse>(`/space/knowledge-bases/${knowledge_base_id}/hit`, {
    body: req,
  })
}

// 获取知识库下文档分页列表数据
export const getKnowledgeDocumentsWithPage = (
  knowledge_base_id: string,
  req: GetKnowledgeDocumentsWithPageRequest = {
    current_page: 1,
    page_size: 20,
    search_word: '',
  },
) => {
  return get<GetKnowledgeDocumentsWithPageResponse>(
    `/space/knowledge-bases/${knowledge_base_id}/documents`,
    {
      params: req,
    },
  )
}

// 获取知识库下指定文档详情
export const getKnowledgeDocument = (
  knowledge_base_id: string,
  document_id: string,
) => {
  return get<GetKnowledgeDocumentResponse>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}`,
  )
}

// 触发指定素材的 L2 深度解析（按需，不做定时轮询）
export const triggerDocumentL2 = (
  knowledge_base_id: string,
  document_id: string,
) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}/l2`,
  )
}

// 重新解析失败/卡住的文档（复用索引任务，I-021）
export const reparseKnowledgeDocument = (
  knowledge_base_id: string,
  document_id: string,
) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}/reparse`,
  )
}

// 删除知识库下指定文档（进入回收站，可指定留存天数）
export const deleteKnowledgeDocument = (
  knowledge_base_id: string,
  document_id: string,
  retentionDays?: number,
) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}/delete`,
    { body: { retention_days: retentionDays } },
  )
}

// 获取文档下片段分页列表
export const getKnowledgeSegmentsWithPage = (
  knowledge_base_id: string,
  document_id: string,
  req: GetKnowledgeSegmentsWithPageRequest,
) => {
  return get<GetKnowledgeSegmentsWithPageResponse>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}/segments`,
    {
      params: req,
    },
  )
}

// 更新文档片段内容或启用状态
export const updateKnowledgeSegment = (
  knowledge_base_id: string,
  document_id: string,
  segment_id: string,
  req: UpdateKnowledgeSegmentRequest,
) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}/segments/${segment_id}`,
    { body: req },
  )
}

// 重新生成知识库图标
export const regenerateKnowledgeBaseIcon = (knowledge_base_id: string) => {
  return post<BaseResponse<{ icon: string }>>(
    `/space/knowledge-bases/${knowledge_base_id}/regenerate-icon`,
  )
}

// 生成知识库图标预览（不保存到知识库）
export const generateKnowledgeBaseIconPreview = (name: string, description: string) => {
  return post<BaseResponse<{ icon: string }>>(
    `/space/knowledge-bases/generate-icon-preview`,
    {
      body: { name, description },
    },
  )
}

// 列出对 Agent 可读的系统知识库（enabled=True），供 App 配置引用
// 用户对系统知识库只读，仅能在 App 配置中引用，无法编辑/删除
export const listReadableSystemKnowledgeBases = (admin = false) => {
  return get<BaseResponse<{ list: Array<{ id: string; name: string; description: string; knowledge_scope: string }> }>>(
    `${admin ? '/admin' : ''}/space/system-knowledge-bases`,
  )
}

// 按时间线编排重建视频（成片编辑器提交）
export const reassembleKnowledgeDocument = (
  knowledge_base_id: string,
  document_id: string,
  req: ReassembleRequest,
) => {
  return post<BaseResponse<{ task_id: string }>>(
    `/space/knowledge-bases/${knowledge_base_id}/documents/${document_id}/reassemble`,
    { body: req },
  )
}
