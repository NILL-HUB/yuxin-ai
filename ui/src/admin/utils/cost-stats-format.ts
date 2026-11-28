/**
 * 成本面板的纯展示工具：时间范围换算、数字格式化与趋势结论。
 *
 * 与视图解耦、不读 DOM / 全局状态，便于单测。时间口径约定：
 * - 接口的 start_at / end_at 是 Unix 秒，后端按 naive UTC 过滤；
 * - 这里用**本地日期**构造日边界（Date#getTime 得到 UTC 毫秒），
 *   因此「今天」统计的是用户本地自然日；
 * - 趋势分桶由后端按 tz_offset_minutes 对齐，返回的 timestamp 是本地桶起点的 UTC epoch。
 */

export type CostRangePreset = 'today' | '7d' | '30d' | 'month'

export type CostTimeseriesPoint = {
  timestamp: number
  total_credits: number
  request_count: number
}

export type TimeseriesSummary = {
  totalCredits: number
  totalRequests: number
  avgCredits: number
  peak: CostTimeseriesPoint | null
}

const pad = (value: number) => String(value).padStart(2, '0')

/** 本地日期 → YYYY-MM-DD。 */
export const formatDate = (date: Date): string =>
  `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`

/** 解析 YYYY-MM-DD（按本地时区；禁止 new Date('YYYY-MM-DD')，那会按 UTC 解析）。 */
export const parseDate = (value: string): Date => {
  const [year, month, day] = String(value || '')
    .split('-')
    .map((part) => Number(part))
  const now = new Date()
  return new Date(
    Number.isFinite(year) ? year : now.getFullYear(),
    Number.isFinite(month) && month > 0 ? month - 1 : now.getMonth(),
    Number.isFinite(day) && day > 0 ? day : now.getDate(),
  )
}

/** 快捷区间 → [start, end]（YYYY-MM-DD，含首尾）。 */
export const rangePresetToDates = (
  preset: CostRangePreset,
  now = new Date(),
): [string, string] => {
  const end = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const start = new Date(end)
  if (preset === '7d') start.setDate(start.getDate() - 6)
  else if (preset === '30d') start.setDate(start.getDate() - 29)
  else if (preset === 'month') start.setDate(1)
  return [formatDate(start), formatDate(end)]
}

/** 日期范围 → 接口 Unix 秒（本地 00:00:00 ~ 23:59:59）。 */
export const dateRangeToUnix = (
  range: string[] | [string, string],
): { start_at: number; end_at: number } => {
  const startValue = range[0] || formatDate(new Date())
  const endValue = range[1] || startValue
  const start = parseDate(startValue)
  const end = parseDate(endValue)
  return {
    start_at: Math.floor(start.getTime() / 1000),
    end_at: Math.floor(end.getTime() / 1000) + 24 * 3600 - 1,
  }
}

/** 日期范围的本地天数（含首尾），用于「平均每天」。 */
export const countRangeDays = (range: string[] | [string, string]): number => {
  const startValue = range[0] || formatDate(new Date())
  const endValue = range[1] || startValue
  const diff = Math.round(
    (parseDate(endValue).getTime() - parseDate(startValue).getTime()) / 86400000,
  )
  return Math.max(1, diff + 1)
}

/** 当前时区相对 UTC 的偏移（分钟，东区为正），供趋势按本地自然日分桶。 */
export const localTzOffsetMinutes = (now = new Date()): number => -now.getTimezoneOffset()

// 数字格式化已抽到跨页面单一来源 number-format；这里保留 re-export 供既有导入方使用
export { formatNumber, formatCompactNumber, formatPercent } from './number-format'

/** 趋势汇总：合计、每桶均值（图表粒度）与峰值桶。 */
export const summarizeTimeseries = (points: CostTimeseriesPoint[]): TimeseriesSummary => {
  let totalCredits = 0
  let totalRequests = 0
  let peak: CostTimeseriesPoint | null = null
  for (const point of points || []) {
    totalCredits += point.total_credits || 0
    totalRequests += point.request_count || 0
    if (!peak || (point.total_credits || 0) > (peak.total_credits || 0)) peak = point
  }
  const avgCredits = points.length ? Math.round((totalCredits / points.length) * 100) / 100 : 0
  return { totalCredits, totalRequests, avgCredits, peak }
}

/** 趋势桶标签：按天 MM-DD；按小时 MM-DD HH:00（本地时区）。 */
export const formatBucketLabel = (
  timestamp: number,
  granularity: 'day' | 'hour',
): string => {
  const date = new Date(timestamp * 1000)
  const day = `${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
  return granularity === 'hour' ? `${day} ${pad(date.getHours())}:00` : day
}

/** 更新时间文案：HH:mm（当天）或 MM-DD HH:mm。 */
export const formatUpdatedAt = (date: Date, current = new Date()): string => {
  const time = `${pad(date.getHours())}:${pad(date.getMinutes())}`
  const sameDay =
    date.getFullYear() === current.getFullYear() &&
    date.getMonth() === current.getMonth() &&
    date.getDate() === current.getDate()
  return sameDay ? time : `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${time}`
}
