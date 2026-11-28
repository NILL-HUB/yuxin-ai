/**
 * 管理端通用相对时间（跨页面单一来源）。
 *
 * 支持三种输入：epoch 毫秒、epoch 秒（工具目录/提案/审计记录）与 naive UTC ISO
 * （自进化状态等后端字段无时区后缀，直接 new Date 会被当成本地时间，偏 8 小时）。
 * `relativeTimeLabel` 直接产出 i18n 文案（common.relativeTime.*），供各 admin 页面复用。
 */

import { formatNaiveUtcIso } from '@/shared/utils/time-formatter'

export type RelativeTimeParts =
  | { unit: 'now' }
  | { unit: 'minute' | 'hour' | 'day'; value: number }
  | { unit: 'date'; value: number }

/** epoch 毫秒 → 相对时间分段：<1 分钟 now；<1 小时 minute；<1 天 hour；<30 天 day；否则 date。 */
export const relativePartsFromMs = (ms: number, now = Date.now()): RelativeTimeParts => {
  const diff = Math.max(0, now - ms)
  const minutes = Math.floor(diff / 60000)
  if (minutes < 1) return { unit: 'now' }
  if (minutes < 60) return { unit: 'minute', value: minutes }
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return { unit: 'hour', value: hours }
  const days = Math.floor(hours / 24)
  if (days < 30) return { unit: 'day', value: days }
  return { unit: 'date', value: ms }
}

/** epoch 秒（接口常见）→ 相对时间分段；空值返回 null。 */
export const relativePartsFromSeconds = (
  ts: number | null | undefined,
  now = Date.now(),
): RelativeTimeParts | null => {
  const seconds = Number(ts)
  if (!Number.isFinite(seconds) || seconds <= 0) return null
  return relativePartsFromMs(seconds * 1000, now)
}

/** naive UTC ISO → epoch ms；无时区后缀按 UTC 解析，避免 8 小时偏差。 */
export const parseNaiveUtcMs = (iso: string | null | undefined): number | null => {
  const raw = String(iso || '').trim()
  if (!raw) return null
  const hasTimeZone = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(raw)
  const ms = Date.parse(hasTimeZone ? raw : `${raw}Z`)
  return Number.isNaN(ms) ? null : ms
}

/** naive UTC ISO → 相对时间分段；空值返回 null。 */
export const relativePartsFromIso = (
  iso: string | null | undefined,
  now = Date.now(),
): RelativeTimeParts | null => {
  const ms = parseNaiveUtcMs(iso)
  return ms === null ? null : relativePartsFromMs(ms, now)
}

/**
 * naive UTC ISO → 相对时间文案（i18n `common.relativeTime.*`）；
 * 超过 30 天回落为「月-日 时:分」，空值返回 fallback。
 */
export const relativeTimeLabel = (
  iso: string | null | undefined,
  t: (key: string, named?: Record<string, unknown>) => string,
  fallback = '',
): string => {
  const parts = relativePartsFromIso(iso)
  if (!parts) return fallback
  if (parts.unit === 'now') return t('common.relativeTime.justNow')
  if (parts.unit === 'minute') return t('common.relativeTime.minutesAgo', { n: parts.value })
  if (parts.unit === 'hour') return t('common.relativeTime.hoursAgo', { n: parts.value })
  if (parts.unit === 'day') return t('common.relativeTime.daysAgo', { n: parts.value })
  return formatNaiveUtcIso(iso).slice(5, 16)
}
