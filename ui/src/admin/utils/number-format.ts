/**
 * 管理端展示用的通用数字格式化（跨页面单一来源）。
 *
 * 成本面板与自进化观测等页面的「大数字」统一走这里，避免各页各写一套缩写规则。
 */

/** 普通数字（千分位，最多两位小数）。 */
export const formatNumber = (value: number, locale = 'zh-CN'): string => {
  const safe = Number.isFinite(value) ? value : 0
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(safe)
}

/** 紧凑数字：过万后按万/亿（中文）或 K/M（英文）缩写，保留 1 位小数。 */
export const formatCompactNumber = (value: number, locale = 'zh-CN'): string => {
  const safe = Number.isFinite(value) ? value : 0
  if (Math.abs(safe) < 10000) return formatNumber(safe, locale)
  return new Intl.NumberFormat(locale, {
    notation: 'compact',
    maximumFractionDigits: 1,
  }).format(safe)
}

/** 百分比：最多 1 位小数，去掉无意义的 .0。 */
export const formatPercent = (value: number): string => {
  const safe = Number.isFinite(value) ? value : 0
  return `${Math.round(safe * 10) / 10}%`
}
