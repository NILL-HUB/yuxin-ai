/**
 * 对话附件分流：一个「+」号选中的任意文件，按类型走各自的上传通道。
 *
 * ## 为什么需要这一层（2026-12-04）
 *
 * 改造前 `ChatComposer` 有**三个**上传按钮（`+` 只收图片、麦克风只收音频、
 * 摄像机只收视频），用户必须先判断类型再点对应按钮——这既不直观，也让
 * 「传个 PDF」变得根本做不到。现在入口合并成一个 `+`（`accept` 不设限制），
 * 由本模块按扩展名分流。
 *
 * ## 判定顺序（不能只看 MIME）
 *
 * 浏览器给的 `File.type` 常为空（尤其是 .md / .csv / 部分 .mov），
 * 所以必须「MIME 优先、扩展名兜底」，两者都不命中才算不支持。
 *
 * ## 单一事实源
 *
 * 各类型的数量与体积上限集中在这里的常量，宿主页面不再各写一套。
 * 与后端保持一致：
 * - 图片 5 张 / 10MB（`ALLOWED_IMAGE_EXTENSION`、`MAX_IMAGE_UPLOAD_BYTES`）
 * - 音频 3 段 / 20MB（`MAX_AUDIO_ITEMS`、路由硬编码 20MB）
 * - 视频 2 段 / 50MB（`MAX_VIDEO_ITEMS`、路由硬编码 50MB）
 * - 文档 5 份 / 走 `/upload-files/file`（服务端 200MB 上限）
 */

export type AttachmentKind = 'image' | 'audio' | 'video' | 'document' | 'unsupported'

/** 每类附件的数量上限（与后端 schema / MediaCaptionService 对齐） */
export const ATTACHMENT_LIMITS: Record<Exclude<AttachmentKind, 'unsupported'>, number> = {
  image: 5,
  audio: 3,
  video: 2,
  document: 5,
}

/** 单文件体积上限（字节） */
export const ATTACHMENT_MAX_BYTES: Record<Exclude<AttachmentKind, 'unsupported'>, number> = {
  image: 10 * 1024 * 1024,
  audio: 20 * 1024 * 1024,
  video: 50 * 1024 * 1024,
  document: 200 * 1024 * 1024,
}

const IMAGE_EXTENSIONS = ['jpg', 'jpeg', 'png', 'webp', 'gif', 'svg', 'bmp']
const AUDIO_EXTENSIONS = ['mp3', 'wav', 'm4a', 'aac', 'flac', 'ogg', 'amr']
const VIDEO_EXTENSIONS = ['mp4', 'mov', 'avi', 'mkv', 'webm']
const DOCUMENT_EXTENSIONS = [
  'pdf', 'doc', 'docx', 'ppt', 'pptx', 'xls', 'xlsx',
  'csv', 'md', 'markdown', 'txt', 'html', 'htm', 'xml',
]

export const attachmentExtension = (fileName: string): string => {
  const name = String(fileName || '').toLowerCase()
  const dot = name.lastIndexOf('.')
  return dot >= 0 ? name.slice(dot + 1) : ''
}

/**
 * 判定文件类型。MIME 优先，扩展名兜底。
 *
 * 为什么不纯用 MIME：`File.type` 在部分浏览器/系统对 .md、.csv、.mkv 返回空串，
 * 只看 MIME 会把能处理的文档判成不支持。
 */
export const classifyAttachment = (file: File): AttachmentKind => {
  const mime = String(file?.type || '').toLowerCase()
  const ext = attachmentExtension(String(file?.name || ''))

  if (mime.startsWith('image/') || IMAGE_EXTENSIONS.includes(ext)) return 'image'
  if (mime.startsWith('audio/') || AUDIO_EXTENSIONS.includes(ext)) return 'audio'
  if (mime.startsWith('video/') || VIDEO_EXTENSIONS.includes(ext)) return 'video'
  if (DOCUMENT_EXTENSIONS.includes(ext)) return 'document'
  // MIME 说是文本类（text/plain、application/pdf 等）也归文档
  if (mime.startsWith('text/') || mime === 'application/pdf') return 'document'
  return 'unsupported'
}

export type ClassifiedFiles = {
  image: File[]
  audio: File[]
  video: File[]
  document: File[]
  unsupported: File[]
}

/** 把选中的文件按类型分组（保持用户选择顺序） */
export const classifyFiles = (files: File[] | FileList): ClassifiedFiles => {
  const list = Array.from(files || [])
  const grouped: ClassifiedFiles = {
    image: [], audio: [], video: [], document: [], unsupported: [],
  }
  for (const file of list) {
    grouped[classifyAttachment(file)].push(file)
  }
  return grouped
}

/**
 * 校验单个文件是否可加入（数量 + 体积），返回拒绝原因（空串=通过）。
 *
 * `currentCount` 是该类型**已有**的数量。提示语由调用方用 i18n 渲染，
 * 这里只返回结构化原因，避免 hook 里硬编码中文。
 */
export type RejectReason =
  | { code: 'unsupported'; extension: string }
  | { code: 'too_large'; kind: AttachmentKind; limitMb: number }
  | { code: 'too_many'; kind: AttachmentKind; limit: number }

export const checkAttachment = (
  file: File,
  currentCount: number,
): RejectReason | null => {
  const kind = classifyAttachment(file)
  if (kind === 'unsupported') {
    return { code: 'unsupported', extension: attachmentExtension(file.name) || '未知' }
  }
  const maxBytes = ATTACHMENT_MAX_BYTES[kind]
  if (file.size > maxBytes) {
    return { code: 'too_large', kind, limitMb: Math.round(maxBytes / (1024 * 1024)) }
  }
  const limit = ATTACHMENT_LIMITS[kind]
  if (currentCount >= limit) {
    return { code: 'too_many', kind, limit }
  }
  return null
}

/**
 * 取本机文件的真实路径（桌面端 Electron / 手机 App Android）。
 *
 * 为什么要它：文档/视频动辄几个 G，上传到服务端既慢又占存储，而解析只需要
 * 「读一遍」。能拿到真实路径就交给服务端按需读字节（`local://` 前缀），
 * 原文件不上云；浏览器拿不到路径，只能走上传。
 *
 * 三条链路（按可用性依次尝试）：
 * 1. **桌面端**：Electron `yujianwoDesktop.getPathForFile()`（webUtils）；
 * 2. **手机 App**：Android 自定义插件 `LocalFile.resolvePath()`——
 *    但 Android 10+ 很多文件只有 `content://` URI、**没有稳定路径**，
 *    这时返回空串，调用方走上传（由 App 读字节）；
 * 3. **浏览器**：都不可用，返回空串。
 *
 * 返回值空串即表示「按普通上传处理」，不会报错。
 */
type DesktopPathBridge = { getPathForFile?: (file: File) => Promise<string> | string }

export const resolveLocalFilePath = async (file: File): Promise<string> => {
  if (typeof window === 'undefined') return ''

  // 1) 桌面端：Electron 主进程给真实路径
  const bridge = (window as unknown as { yujianwoDesktop?: DesktopPathBridge }).yujianwoDesktop
  if (bridge && typeof bridge.getPathForFile === 'function') {
    try {
      const raw = await bridge.getPathForFile(file)
      const path = String(raw || '').trim()
      if (path) return path
    } catch {
      // 落到手机端/上传链路
    }
  }

  // 2) 手机 App：Android 插件把 content:// URI 解析成真实路径
  //    uri 来自选择器（Android WebView 的 File 对象没有 path，只能从 URI 反解）
  const uri = (file as unknown as { uri?: string }).uri
  if (uri) {
    try {
      const { resolveLocalFileInfo } = await import('@/shared/utils/native-bridge')
      const info = await resolveLocalFileInfo(uri)
      if (info && info.path) return info.path
    } catch {
      // 插件不可用或解析失败：走上传
    }
  }

  return ''
}

/** 本地路径 → `local://` 标识（服务端据此从设备侧按需读取字节）。 */
export const toLocalFileRef = (localPath: string): string =>
  String(localPath || '').trim() ? `local://${String(localPath).trim()}` : ''

/**
 * 走分片上传的阈值（字节）：超过就走 `/space/chunked-uploads/*`。
 *
 * 为什么是 64MB：与后端 `/upload-files/file` 的读流上限同量级（`MAX_UPLOAD_FILE_BYTES`），
 * 超过它单次 multipart 会被拒；而且整文件进内存对手机不友好。
 * 手机端 `content://` 文件没有稳定路径、必须上传，分片是唯一可行通道。
 */
export const ATTACHMENT_CHUNKED_THRESHOLD = 64 * 1024 * 1024
