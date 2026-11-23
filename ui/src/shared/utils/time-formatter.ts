import moment from 'moment'

/**
 * 将 Unix 时间戳（秒）格式化为 Asia/Shanghai 时区的字符串
 * @param timestamp - Unix 时间戳（秒级）
 * @param format - 格式化字符串，默认为 'MM-DD HH:mm'
 * @returns 格式化后的时间字符串
 */
export function formatTimestamp(timestamp: number | null | undefined, format: string = 'MM-DD HH:mm'): string {
  if (!timestamp) {
    return ''
  }

  // 将秒级时间戳转换为毫秒
  const milliseconds = timestamp * 1000

  // 创建 moment 对象并转换为 Asia/Shanghai 时区
  // 使用 UTC 时间戳创建，然后转换为目标时区
  const date = moment.utc(milliseconds).utcOffset(8 * 60) // UTC+8 是 Asia/Shanghai

  return date.format(format)
}

/**
 * 格式化为 'MM-DD HH:mm' 格式
 */
export function formatTimestampShort(timestamp: number | null | undefined): string {
  return formatTimestamp(timestamp, 'MM-DD HH:mm')
}

/**
 * 格式化为 'YYYY-MM-DD HH:mm:ss' 格式
 */
export function formatTimestampLong(timestamp: number | null | undefined): string {
  return formatTimestamp(timestamp, 'YYYY-MM-DD HH:mm:ss')
}

/**
 * 格式化为 'YYYY-MM-DD' 格式
 */
export function formatTimestampDate(timestamp: number | null | undefined): string {
  return formatTimestamp(timestamp, 'YYYY-MM-DD')
}

/**
 * 格式化为 'HH:mm:ss' 格式
 */
export function formatTimestampTime(timestamp: number | null | undefined): string {
  return formatTimestamp(timestamp, 'HH:mm:ss')
}

/**
 * 后端 naive UTC 的 ISO 字符串（如设备 `last_seen_at`，无时区后缀）→ 展示时间。
 *
 * JS 会把无时区后缀的 ISO 当本地时间解析，直接 `new Date()` 会偏差 8 小时；
 * 这里统一按 UTC 解析，再走 `formatTimestamp*` 的 UTC+8 展示口径。
 */
export function formatNaiveUtcIso(value: string | null | undefined): string {
  const raw = String(value || '').trim()
  if (!raw) return ''
  const hasTimeZone = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(raw)
  const ms = Date.parse(hasTimeZone ? raw : `${raw}Z`)
  if (Number.isNaN(ms)) return ''
  return formatTimestampLong(Math.floor(ms / 1000))
}
