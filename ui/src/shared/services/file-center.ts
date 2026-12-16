import { del, get, patch, post } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'
import type {
  FileCenterAddToKnowledgeResult,
  FileCenterAllFilesPage,
  FileCenterChildren,
  FileCenterEntry,
  FileCenterKnowledgeOptions,
} from '@/shared/models/file-center'
import type { RecycleDeleteReceipt } from '@/shared/utils/recycle-delete-feedback'

/**
 * 列出某目录下的直接子节点（parentId 为空表示账号根）。
 */
export const listFileCenterEntries = async (
  parentId: string | null = null,
): Promise<FileCenterChildren> => {
  const response = await get<BaseResponse<FileCenterChildren>>('/space/files', {
    params: parentId ? { parent_id: parentId } : {},
  })
  return response.data
}

/**
 * 「全部文件」平铺视图：账号下已入树的文件（分页，按创建时间倒序）。
 */
export const listAllFileCenterFiles = async (
  page = 1,
  pageSize = 20,
  keyword = '',
  source = '',
): Promise<FileCenterAllFilesPage> => {
  const response = await get<BaseResponse<FileCenterAllFilesPage>>('/space/files/all', {
    params: {
      page,
      page_size: pageSize,
      keyword: keyword || undefined,
      source: source || undefined,
    },
  })
  return response.data
}

/** 文件中心条目可加入的个人知识库选项。 */
export const getFileCenterKnowledgeOptions = async (
  entryId: string,
): Promise<FileCenterKnowledgeOptions> => {
  const response = await get<BaseResponse<FileCenterKnowledgeOptions>>(
    `/space/files/${entryId}/knowledge-options`,
  )
  return response.data
}

/** 把文件中心条目加入知识库（同库幂等；跨库需 confirmDuplicate=true）。 */
export const addFileCenterEntryToKnowledgeBase = async (
  entryId: string,
  payload: {
    knowledge_base_id: string
    partition_id?: string | null
    confirm_duplicate?: boolean
  },
): Promise<FileCenterAddToKnowledgeResult> => {
  const response = await post<BaseResponse<FileCenterAddToKnowledgeResult>>(
    `/space/files/${entryId}/add-to-knowledge-base`,
    { body: JSON.stringify(payload) },
  )
  return response.data
}

/**
 * 新建目录。
 */
export const createFileCenterFolder = async (
  parentId: string | null,
  name: string,
): Promise<FileCenterEntry> => {
  const response = await post<BaseResponse<FileCenterEntry>>('/space/files/folders', {
    body: JSON.stringify({ parent_id: parentId, name }),
  })
  return response.data
}

/**
 * 重命名 / 移动（传 name 为改名；传 parent_id 为移动）。
 */
export const updateFileCenterEntry = async (
  entryId: string,
  payload: { name?: string; parent_id?: string | null },
): Promise<FileCenterEntry> => {
  const response = await patch<BaseResponse<FileCenterEntry>>(`/space/files/${entryId}`, {
    body: JSON.stringify(payload),
  })
  return response.data
}

/**
 * 删除节点（文件入回收站可恢复；目录递归）。
 *
 * 返回删除回执：目录删除会汇总后代文件的体积/自动清理摘要；单条超过回收站
 * 上限时 `oversize_purged=true`（已直接永久删除）。
 */
export const deleteFileCenterEntry = async (
  entryId: string,
): Promise<RecycleDeleteReceipt | null> => {
  const response = await del<BaseResponse<RecycleDeleteReceipt>>(`/space/files/${entryId}`)
  return response.data ?? null
}

/**
 * 把已上传的 upload_file 挂入指定目录（配合既有上传接口使用）。
 */
export const importFileCenterUpload = async (
  uploadFileId: string,
  parentId: string | null,
  name: string,
): Promise<FileCenterEntry> => {
  const response = await post<BaseResponse<FileCenterEntry>>('/space/files/import', {
    body: JSON.stringify({ upload_file_id: uploadFileId, parent_id: parentId, name }),
  })
  return response.data
}

/**
 * 用户主动上传文件到文件中心（挂入指定目录；同级重名自动加序号后缀）。
 */
export const uploadFileCenterFile = async (
  file: File,
  parentId: string | null = null,
): Promise<FileCenterEntry> => {
  const formData = new FormData()
  formData.append('file', file)
  if (parentId) formData.append('parent_id', parentId)
  const response = await post<BaseResponse<FileCenterEntry>>('/space/files/upload', {
    body: formData,
  })
  return response.data
}

/** 保存编辑结果（双快照：原始版本自动留存一版；base_version 为读取时的 upload_file_id） */
export type FileCenterEditResult = {
  ok: boolean
  entry_id: string
  upload_file_id: string
  name: string
  extension: string
  url: string
}

/**
 * 保存文本编辑为当前版本（base_version 乐观锁：版本不一致会被拒绝，避免覆盖较新内容）。
 */
export const saveFileCenterContent = async (
  entryId: string,
  payload: { content: string; base_version: string },
): Promise<FileCenterEditResult> => {
  const response = await post<BaseResponse<FileCenterEditResult>>(
    `/space/files/${entryId}/content`,
    { body: JSON.stringify(payload) },
  )
  return response.data
}

/**
 * 用原始快照覆盖当前内容（恢复到首次编辑前的版本）。
 */
export const restoreFileCenterOriginal = async (
  entryId: string,
): Promise<FileCenterEditResult> => {
  const response = await post<BaseResponse<FileCenterEditResult>>(
    `/space/files/${entryId}/restore-original`,
  )
  return response.data
}

/** 结构化读取结果（表格/幻灯片可视化编辑器用） */
export type FileCenterStructure = {
  entry_id: string
  name: string
  extension: string
  base_version: string
  structure: Record<string, unknown>
}

/**
 * 读取办公文档的结构化内容（xlsx 工作表 / pptx 每页文本等，含当前版本 base_version）。
 */
export const getFileCenterStructure = async (
  entryId: string,
): Promise<FileCenterStructure> => {
  const response = await get<BaseResponse<FileCenterStructure>>(
    `/space/files/${entryId}/structure`,
  )
  return response.data
}

/**
 * 应用结构化编辑操作（工作台可视化编辑器；服务端与 edit_document 工具同一引擎）。
 */
export const applyFileCenterOps = async (
  entryId: string,
  payload: { base_version: string; ops: Record<string, unknown>[] },
): Promise<FileCenterEditResult> => {
  const response = await post<BaseResponse<FileCenterEditResult>>(
    `/space/files/${entryId}/ops`,
    { body: JSON.stringify(payload) },
  )
  return response.data
}
