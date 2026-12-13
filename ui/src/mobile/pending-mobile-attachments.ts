/**
 * 首页 → 对话页的附件交接（2026-12-13）。
 *
 * 移动端首页的「+」先把文件上传成 URL/key，再导航到 `/m/session/...`。
 * 附件列表不是字符串，塞不进 query；用一个模块级一次性交接槽：
 * 首页在真正跳转前 stage，对话页 `openSession().then(consumeDraft)` 时 take。
 *
 * 只做一次性消费：对话页取走后立即清空，避免返回首页再进另一个会话时
 * 把上一批附件重复带上。
 */

export type MobilePendingAttachments = {
  imageUrls: string[]
  audioUrls: string[]
  videoUrls: string[]
  documentKeys: string[]
  documentNames: string[]
}

let pending: MobilePendingAttachments | null = null

const copyList = (values: string[] | undefined): string[] => [...(values || [])]

export const stageMobileAttachments = (
  attachments: Partial<MobilePendingAttachments>,
): void => {
  const hasAny =
    (attachments.imageUrls || []).length > 0 ||
    (attachments.audioUrls || []).length > 0 ||
    (attachments.videoUrls || []).length > 0 ||
    (attachments.documentKeys || []).length > 0
  if (!hasAny) {
    pending = null
    return
  }
  pending = {
    imageUrls: copyList(attachments.imageUrls),
    audioUrls: copyList(attachments.audioUrls),
    videoUrls: copyList(attachments.videoUrls),
    documentKeys: copyList(attachments.documentKeys),
    documentNames: copyList(attachments.documentNames),
  }
}

/** 取走交接附件（一次性）；没有则返回 null。 */
export const takeMobileAttachments = (): MobilePendingAttachments | null => {
  const value = pending
  pending = null
  return value
}

/** 排障/测试用：清空未消费的交接附件。 */
export const clearMobileAttachments = (): void => {
  pending = null
}
