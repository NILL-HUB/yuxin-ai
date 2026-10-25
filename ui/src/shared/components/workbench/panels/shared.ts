/**
 * 工作台作业面共享工具：把 payload 解析成可预览的来源。
 *
 * 解析顺序：payload.url 直用 → document_id + knowledge_base_id 走文档详情
 * （playback_url / frame_url）。两者都没有时返回 null，由调用方给可读提示。
 */
import { getKnowledgeDocument } from '@/shared/services/knowledge-base'
import type { WorkbenchPayload } from '@/shared/views/workbench'

export type PreviewSource = {
  url: string
  name: string
  extension: string
  mime?: string
}

export const extensionOf = (name: string): string => {
  const match = /\.([a-z0-9]+)\s*$/i.exec(String(name || ''))
  return match ? match[1].toLowerCase() : ''
}

export const resolvePreviewSource = async (
  payload: WorkbenchPayload,
): Promise<PreviewSource | null> => {
  const directUrl = String(payload.url || '').trim()
  const rawName = String(payload.name || '').trim()
  if (directUrl) {
    return {
      url: directUrl,
      name: rawName,
      extension: String(payload.extension || '').trim() || extensionOf(rawName),
    }
  }
  const documentId = String(payload.document_id || payload.id || '').trim()
  const knowledgeBaseId = String(payload.knowledge_base_id || '').trim()
  if (!documentId || !knowledgeBaseId) return null
  const response = await getKnowledgeDocument(knowledgeBaseId, documentId)
  const record = (response?.data || {}) as Record<string, unknown>
  const url = String(record.playback_url || record.frame_url || '').trim()
  if (!url) return null
  const name = String(record.name || rawName || documentId)
  return {
    url,
    name,
    extension: String(payload.extension || '').trim() || extensionOf(name),
    mime: String(record.content_type || ''),
  }
}
