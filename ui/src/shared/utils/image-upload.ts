/** 图片上传的前端校验（单一权威）：与后端 MAX_IMAGE_UPLOAD_BYTES 对齐。
 *
 * 覆盖入口：会话 composer / 应用对话 / Web App 预览 / 移动端 / 头像 / 知识库封面 / MCP 图标。
 * 纯前端校验只是即时提示，后端仍会按 Content-Length 拒绝（防绕过）。
 */
import { i18n } from '@/shared/i18n'

export const MAX_IMAGE_BYTES = 10 * 1024 * 1024
export const MAX_IMAGE_MB = 10

/** 与后端 ALLOWED_IMAGE_EXTENSION 对齐；HEIC/BMP/TIFF 不在白名单内。 */
const ALLOWED_IMAGE_MIME = new Set([
  'image/jpeg',
  'image/png',
  'image/webp',
  'image/gif',
  'image/svg+xml',
])

/**
 * 返回错误文案（应拒绝上传），通过则返回 null。
 * 允许 `file.type` 为空（部分系统对拖拽文件不填 type），此时交给后端扩展名白名单兜底。
 */
export function validateImageFile(file: File): string | null {
  if (file.size > MAX_IMAGE_BYTES) {
    return i18n.global.t('common.errors.imageTooLarge', { size: MAX_IMAGE_MB }) as string
  }
  const type = (file.type || '').toLowerCase()
  if (type && !ALLOWED_IMAGE_MIME.has(type)) {
    return i18n.global.t('common.errors.imageFormatUnsupported') as string
  }
  return null
}
