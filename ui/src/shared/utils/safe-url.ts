/**
 * 用户可见内容的 URL 白名单（单一权威入口）。
 *
 * 允许：
 * - `http:` / `https:` 绝对地址（外链、远端附件）
 * - 站内相对路径：单 `/` 开头（`/api/files/1`）、`./`、`../`、普通相对文件名（`images/cover.png`）
 * - `#anchor` 锚点（仅 Markdown 链接）
 * - `mailto:`（仅 Markdown 链接）
 *
 * 拒绝：
 * - `javascript:` / `data:` / `vbscript:` / `file:` 等任何带协议的地址（相对路径判定直接拒绝 scheme）
 * - 协议相对地址 `//evil.com` / `/\evil.com` / `\\evil.com`（浏览器会解析为外链）
 * - 无法解析的畸形地址、含控制字符的地址
 *
 * 使用约定：渲染 `href` / 把地址交给预览器之前，一律先过这里；
 * 不返回可点击地址时由调用方降级为纯文本，禁止直接把原始值塞进 `href`。
 */

const ALLOWED_PROTOCOLS = new Set(['http:', 'https:'])
const DANGEROUS_SCHEME_RE = /^(?:javascript|data|vbscript|file):/i
const ANY_SCHEME_RE = /^[a-z][a-z0-9+.-]*:/i
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/

const normalizeUrlInput = (value: unknown): string => String(value ?? '').trim()

/** 去掉空白/控制字符后再判断协议，防 `java\nscript:` 一类绕过。 */
const hasDangerousScheme = (value: string): boolean =>
  DANGEROUS_SCHEME_RE.test(value.replace(/[\u0000-\u0020]+/g, ''))

/** `//host`、`/\host`、`\\host`、`\/host` 都会被浏览器归一成协议相对地址。 */
const hasProtocolRelativePrefix = (value: string): boolean => {
  const head = value.slice(0, 2)
  return head === '//' || head === '/\\' || head === '\\\\' || head === '\\/'
}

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

/**
 * 站内相对地址：无协议、非协议相对、非控制字符。
 * 覆盖 `/path`、`./path`、`../path`、`images/cover.png` 等形态。
 */
export const isRelativeUrl = (value: unknown): boolean => {
  const url = normalizeUrlInput(value)
  if (!url || CONTROL_CHAR_RE.test(url)) return false
  if (hasDangerousScheme(url) || ANY_SCHEME_RE.test(url)) return false
  return !hasProtocolRelativePrefix(url)
}

/** 以单 `/` 开头的站内绝对路径（不含协议相对地址）。 */
export const isSiteRelativeUrl = (value: unknown): boolean => {
  const url = normalizeUrlInput(value)
  if (!isRelativeUrl(url) || !url.startsWith('/')) return false
  return true
}

/** 站内资源（图片/附件/预览）：http(s) 或任意相对路径（锚点不是资源，拒绝）。 */
export const isSafeResourceUrl = (value: unknown): boolean => {
  const url = normalizeUrlInput(value)
  if (url.startsWith('#')) return false
  return isExternalHttpUrl(url) || isRelativeUrl(url)
}

/** Markdown 链接：在资源地址之外额外允许锚点与 mailto。 */
export const isSafeMarkdownLink = (value: unknown): boolean => {
  const url = normalizeUrlInput(value)
  if (!url || CONTROL_CHAR_RE.test(url) || hasDangerousScheme(url)) return false
  if (url.startsWith('#')) return true
  if (/^mailto:/i.test(url)) {
    try {
      return new URL(url).protocol === 'mailto:'
    } catch {
      return false
    }
  }
  return isExternalHttpUrl(url) || isRelativeUrl(url)
}

/** Markdown 图片：只接受 http(s) 与相对路径（`data:` 一律拒绝）。 */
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
