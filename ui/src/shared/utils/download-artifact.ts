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
}

type DesktopSaveBridge = {
  saveFile?: (payload: { url: string; name: string }) => Promise<SaveArtifactResult>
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
      return await bridge.saveFile({ url: href, name: filename })
    } catch (error) {
      return {
        ok: false,
        error: error instanceof Error ? error.message : 'save_failed',
      }
    }
  }

  // Web：先取 blob 才能保证文件名（跨域直链的 download 属性无效）。
  // 超大文件（>256MB）不进内存：直接走浏览器原生流式下载（文件名可能受服务端限制）。
  const BLOB_MAX_BYTES = 256 * 1024 * 1024
  try {
    const response = await fetch(href, { mode: 'cors' })
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const contentLength = Number(response.headers.get('content-length') || 0)
    if (contentLength > BLOB_MAX_BYTES) {
      triggerBrowserDownload(href, filename)
      return { ok: true }
    }
    const blob = await response.blob()
    const objectUrl = URL.createObjectURL(blob)
    triggerBrowserDownload(objectUrl, filename)
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
    return { ok: true }
  } catch {
    // 兜底：直链新窗口下载（文件名可能仍受服务端限制，但至少能下到）
    triggerBrowserDownload(href, filename)
    return { ok: true }
  }
}
