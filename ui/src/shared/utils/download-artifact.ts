/**
 * 产物/附件下载（单一实现，2026-12-10）。
 *
 * 背景（用户实测）：
 * - 浏览器直接点直链时，COS 签名 URL 没有可读文件名，下载得到「一串字符串」；
 * - 桌面客户端点下载会弹浏览器下载，用户希望**选择保存位置、直接存到电脑**。
 *
 * 因此这里统一成两条路径：
 * - **桌面端**：走 `window.yujianwoDesktop.saveFile` → 主进程弹系统「另存为」，
 *   流式写盘（默认目录/文件名由这里算好传过去），不再经过浏览器下载；
 * - **Web 端**：先 fetch 成 blob 再用 `<a download=文件名>` 保存（跨域直链的
 *   `download` 属性会被浏览器忽略，必须先取 blob）；fetch 失败再退回直链。
 */

export type SaveArtifactResult = {
  ok: boolean
  path?: string
  cancelled?: boolean
  error?: string
  /** 实际保存方式：桌面桥 / 浏览器另存为 / 普通下载 */
  method?: 'desktop' | 'picker' | 'browser'
}

type DesktopSaveBridge = {
  saveFile?: (payload: { url: string; name: string }) => Promise<SaveArtifactResult>
}

type FileSystemWritableLike = {
  write: (data: unknown) => Promise<void>
  close: () => Promise<void>
  abort?: () => Promise<void>
}

type FileSystemFileHandleLike = {
  name?: string
  createWritable: () => Promise<FileSystemWritableLike>
}

type WindowWithSaveFilePicker = {
  showSaveFilePicker?: (options: {
    suggestedName?: string
    types?: Array<{ description?: string; accept: Record<string, string[]> }>
  }) => Promise<FileSystemFileHandleLike>
}

/** 从文件名推导 picker 的 accept 类型（拿不准时返回空，不限制）。 */
const buildPickerTypes = (filename: string) => {
  const ext = (filename.match(/\.([a-z0-9]{1,8})$/i) || [])[1]
  if (!ext) return undefined
  const mimeByExt: Record<string, string> = {
    mp4: 'video/mp4',
    mov: 'video/quicktime',
    webm: 'video/webm',
    mp3: 'audio/mpeg',
    wav: 'audio/wav',
    png: 'image/png',
    jpg: 'image/jpeg',
    jpeg: 'image/jpeg',
    webp: 'image/webp',
    pdf: 'application/pdf',
    docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    pptx: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    zip: 'application/zip',
    txt: 'text/plain',
    md: 'text/markdown',
  }
  const mime = mimeByExt[ext.toLowerCase()]
  return mime ? [{ description: ext.toUpperCase(), accept: { [mime]: [`.${ext}`] } }] : undefined
}

/**
 * 从 URL / 名称推导可读文件名（扩展名缺失时从 URL 路径补）。
 * 返回值保证非空、已去掉路径分隔符与 Windows 非法字符。
 */
export const resolveArtifactFilename = (url: string, name?: string): string => {
  const sanitize = (value: string) =>
    String(value || '')
      .trim()
      .split('\\')
      .join('_')
      .replace(/[/:*?"<>|]/g, '_')
      // 去掉开头的点/下划线：`../x` 清洗后是 `__x`，前导分隔符没有意义
      .replace(/^[._]+/, '')
      .slice(0, 180)

  let filename = sanitize(String(name || ''))
  let urlBase = ''
  try {
    const parsed = new URL(url)
    urlBase = sanitize(decodeURIComponent(parsed.pathname.split('/').pop() || ''))
  } catch {
    urlBase = ''
  }
  if (!filename) filename = urlBase
  if (!filename) filename = 'download'

  const hasExtension = /\.[a-z0-9]{1,8}$/i.test(filename)
  const urlExtension = (urlBase.match(/\.[a-z0-9]{1,8}$/i) || [''])[0]
  if (!hasExtension && urlExtension) filename = `${filename}${urlExtension}`
  return filename
}

const triggerBrowserDownload = (href: string, filename: string) => {
  const link = document.createElement('a')
  link.href = href
  link.download = filename
  link.rel = 'noopener'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
}

/**
 * 下载产物。返回结果：
 * - 桌面端：用户在「另存为」里取消 → `{ ok: true, cancelled: true }`
 * - Web 端：触发浏览器下载 → `{ ok: true }`（无法感知最终落盘）
 */
export const saveArtifact = async (
  url: string,
  name?: string,
): Promise<SaveArtifactResult> => {
  const href = String(url || '').trim()
  if (!href) return { ok: false, error: 'empty_url' }
  const filename = resolveArtifactFilename(href, name)

  const bridge = (window as unknown as { yujianwoDesktop?: DesktopSaveBridge }).yujianwoDesktop
  if (bridge?.saveFile) {
    try {
      const result = await bridge.saveFile({ url: href, name: filename })
      return { ...result, method: 'desktop' }
    } catch (error) {
      return {
        ok: false,
        error: error instanceof Error ? error.message : 'save_failed',
      }
    }
  }

  // Web 优先：Chromium 的 File System Access API —— 用户选保存位置，流式写入
  // （不占内存、也不进浏览器默认下载目录）。必须在用户手势内**先弹选择器**。
  const picker = (window as unknown as WindowWithSaveFilePicker).showSaveFilePicker
  if (typeof picker === 'function') {
    let handle: FileSystemFileHandleLike | null = null
    try {
      handle = await picker({ suggestedName: filename, types: buildPickerTypes(filename) })
    } catch (error) {
      // DOMException 不一定是 Error 子类：按 name 判定用户取消
      if ((error as { name?: string } | null)?.name === 'AbortError') {
        return { ok: true, cancelled: true, method: 'picker' }
      }
      // 权限被拒/非安全上下文：回退到普通下载
    }
    if (handle) {
      try {
        const response = await fetch(href, { mode: 'cors' })
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        const writable = await handle.createWritable()
        if (response.body) {
          const reader = response.body.getReader()
          for (;;) {
            const { done, value } = await reader.read()
            if (done) break
            await writable.write(value)
          }
        } else {
          await writable.write(await response.blob())
        }
        await writable.close()
        return { ok: true, method: 'picker' }
      } catch (error) {
        return {
          ok: false,
          error: error instanceof Error ? error.message : 'save_failed',
        }
      }
    }
  }

  // 其它浏览器：先取 blob 才能保证文件名（跨域直链的 download 属性无效）。
  // 超大文件（>256MB）不进内存：直接走浏览器原生流式下载（文件名可能受服务端限制）。
  const BLOB_MAX_BYTES = 256 * 1024 * 1024
  try {
    const response = await fetch(href, { mode: 'cors' })
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const contentLength = Number(response.headers.get('content-length') || 0)
    if (contentLength > BLOB_MAX_BYTES) {
      triggerBrowserDownload(href, filename)
      return { ok: true, method: 'browser' }
    }
    const blob = await response.blob()
    const objectUrl = URL.createObjectURL(blob)
    triggerBrowserDownload(objectUrl, filename)
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
    return { ok: true, method: 'browser' }
  } catch {
    // 兜底：直链新窗口下载（文件名可能仍受服务端限制，但至少能下到）
    triggerBrowserDownload(href, filename)
    return { ok: true, method: 'browser' }
  }
}
