/**
 * 文件中心时间显示（单一权威入口）。
 *
 * 后端 `file_center_entry.created_at` / `upload_file.created_at` 是
 * `CURRENT_TIMESTAMP` 写入的 **UTC-naive** 时间（DB 会话为 UTC），
 * 经 schema 的 `isoformat()` 输出为不含时区的 ISO 字符串（如
 * `2026-11-13T03:47:00`）。直接 `new Date(iso)` 会被浏览器当作**本地时间**，
 * 导致中国时区用户看到的时间比实际早 8 小时（2026-11-13 实测）。
 *
 * 规则：
 * - 无时区后缀的字符串一律按 UTC 解析（补 `Z`），再交给本地时区展示；
 * - 已带 `Z` / `+08:00` 的字符串保持原语义，不做二次偏移；
 * - 桌面端本机文件 `mtime` 是 epoch 毫秒，直接构造 Date。
 */

const HAS_TIMEZONE = /(?:[zZ]|[+-]\d{2}:?\d{2})$/

export const parseFileCenterTime = (
  value: string | number | null | undefined,
): Date | null => {
  if (value === null || value === undefined || value === '') return null
  if (typeof value === 'number') {
    const date = new Date(value)
    return Number.isNaN(date.getTime()) ? null : date
  }
  const raw = value.trim()
  if (!raw) return null
  const normalized = HAS_TIMEZONE.test(raw) ? raw : `${raw}Z`
  const date = new Date(normalized)
  return Number.isNaN(date.getTime()) ? null : date
}

const pad2 = (value: number): string => String(value).padStart(2, '0')

/** 短格式 `MM-DD HH:mm`（本地时区），用于文件卡片元信息。 */
export const formatFileCenterShort = (
  value: string | number | null | undefined,
): string => {
  const date = parseFileCenterTime(value)
  if (!date) return ''
  return `${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(date.getHours())}:${pad2(date.getMinutes())}`
}

/** 完整本地时间 `YYYY/MM/DD HH:mm:ss`，用于本机文件列表。 */
export const formatFileCenterTimestamp = (
  value: string | number | null | undefined,
): string => {
  const date = parseFileCenterTime(value)
  if (!date) return ''
  return `${date.getFullYear()}/${pad2(date.getMonth() + 1)}/${pad2(date.getDate())} ${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`
}
