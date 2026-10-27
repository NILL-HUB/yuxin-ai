/**
 * 用户可见内容的 URL 白名单（单一权威入口）。
 *
 * 允许：
 * - `http:` / `https:` 绝对地址（外链、远端附件）
 * - 站内相对路径（以单个 `/` 开头，如 `/api/files/1`）
 * - `#anchor` 锚点（仅 Markdown 链接）
 * - `mailto:`（仅 Markdown 链接）
 *
 * 拒绝：
 * - `javascript:` / `data:` / `vbscript:` / `file:` 等可执行或本地协议
 * - 协议相对地址 `//evil.com`（会被浏览器当成外链，绕过「站内」判断）
 * - 无法解析的畸形地址、含控制字符的地址
 *
 * 使用约定：渲染 `href` / 把地址交给预览器之前，一律先过这里；
 * 不返回可点击地址时由调用方降级为纯文本，禁止直接把原始值塞进 `href`。
 */

const ALLOWED_PROTOCOLS = new Set(['http:', 'https:'])
const DANGEROUS_SCHEME_RE = /^(?:javascript|data|vbscript|file):/i
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/

const normalizeUrlInput = (value: unknown): string => String(value ?? '').trim()

/** 去掉空白/控制字符后再判断协议，防 `java\nscript:` 一类绕过。 */
const hasDangerousScheme = (value: string): boolean =>
  DANGEROUS_SCHEME_RE.test(value.replace(/[\u0000-\u0020]+/g, ''))

/** 外链（http/https 绝对地址）；畸形地址返回 false。 */
export const isExternalHttpUrl = (value: unknown): boolean => {
  const url = normalizeUrlInput(value)
  if (!url || CONTROL_CHAR_RE.test(url) || hasDangerousScheme(url)) return false
  try {
    return ALLOWED_PROTOCOLS.has(new URL(url).protocol)
  } catch {
    return false
  }
}

/** 站内相对路径：单 `/` 开头；拒绝 `//host` 与 `/\host`（会被解析成外链）。 */
export const isSiteRelativeUrl = (value: unknown): boolean => {
  const url = normalizeUrlInput(value)
  if (!url || CONTROL_CHAR_RE.test(url) || hasDangerousScheme(url)) return false
  if (!url.startsWith('/')) return false
  if (url.startsWith('//') || url.startsWith('/\\')) return false
  return true
}

/** 站内资源（图片/附件/预览）：http(s) 或站内相对路径。 */
export const isSafeResourceUrl = (value: unknown): boolean =>
  isExternalHttpUrl(value) || isSiteRelativeUrl(value)

/** Markdown 链接：在资源地址之外额外允许锚点与 mailto。 */
export const isSafeMarkdownLink = (value: unknown): boolean => {
  const url = normalizeUrlInput(value)
  if (!url || CONTROL_CHAR_RE.test(url) || hasDangerousScheme(url)) return false
  if (url.startsWith('#')) return true
  if (isSiteRelativeUrl(url)) return true
  if (/^mailto:/i.test(url)) {
    try {
      return new URL(url).protocol === 'mailto:'
    } catch {
      return false
    }
  }
  return isExternalHttpUrl(url)
}

/** Markdown 图片：只接受 http(s) 与站内路径（`data:` 一律拒绝）。 */
export const isSafeImageUrl = (value: unknown): boolean => isSafeResourceUrl(value)

/** 返回可直接用于 `href` 的资源地址；不安全时返回空串，调用方不得渲染为链接。 */
export const toSafeResourceHref = (value: unknown): string => {
  const url = normalizeUrlInput(value)
  return isSafeResourceUrl(url) ? url : ''
}

/** 返回可安全渲染的 Markdown 链接地址；不安全时返回空串。 */
export const toSafeMarkdownHref = (value: unknown): string => {
  const url = normalizeUrlInput(value)
  return isSafeMarkdownLink(url) ? url : ''
}
