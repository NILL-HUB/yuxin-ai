/**
 * 用户可读的耗时格式化（对话与耗时展示的单一权威实现，2026-10-14 产品要求）。
 *
 * 规则：一律「时/分/秒」分段、零换算——
 *   - 不足 1 秒：`0.03秒`（两位小数，工具调用等亚秒级场景；30ms → 0.03秒）
 *   - 不足 1 分钟：`18秒`（整数）
 *   - 1 分钟以上：`22分5秒`（整分时刻省略「0秒」→ `1分`）
 *   - 1 小时以上：`1小时2分5秒`（省略尾随零段 → `1小时1分` / `1小时`，中间零保留）
 *   - 1 天以上：`1天1小时`（秒级在数天尺度无意义）
 * 为什么不用 `3725.18s` / `1325ms` / 截断为整分钟：它们都要用户自己心算，或另起
 * 一套毫秒/英文单位；且与进行中走表的读数格式不一致（完成瞬间会「换挡」）。进行中
 * （useLiveElapsedSeconds）与完成后共用本函数，保证读数只变数值、不变单位体系。
 *
 * 用户端 / 桌面壳 / admin / 手机壳复用同一 ui 工程，本模块即四端的单一权威实现；
 * 展示耗时禁止在组件内自写 `` `${ms}ms` `` / `` `${v.toFixed(3)}s` `` 一类格式。
 *
 * 单位文案走 i18n（`common.duration.*`），本模块只负责分段。
 */
export type DurationTranslate = (key: string, named?: Record<string, unknown>) => string

const SECONDS_PER_MINUTE = 60
const SECONDS_PER_HOUR = 3600
const SECONDS_PER_DAY = 86400

export const formatDuration = (seconds: number, t: DurationTranslate): string => {
  const raw = Number(seconds)
  if (!Number.isFinite(raw) || raw <= 0) {
    return t('common.duration.seconds', { value: '0' })
  }
  if (raw < 1) {
    // 亚秒级（30ms 的工具调用等）收束进「秒」体系、保留两位小数，不另起毫秒单位；
    // 四舍五入到 1.00 时按 1 秒走整数分支，避免与 `1秒` 出现两种写法。
    const hundredths = Math.round(raw * 100) / 100
    return t('common.duration.seconds', {
      value: hundredths >= 1 ? 1 : hundredths.toFixed(2),
    })
  }

  const total = Math.floor(raw)

  const days = Math.floor(total / SECONDS_PER_DAY)
  const hours = Math.floor((total % SECONDS_PER_DAY) / SECONDS_PER_HOUR)
  const minutes = Math.floor((total % SECONDS_PER_HOUR) / SECONDS_PER_MINUTE)
  const secs = total % SECONDS_PER_MINUTE

  if (days > 0) {
    return hours > 0
      ? t('common.duration.daysHours', { days, hours })
      : t('common.duration.days', { value: days })
  }
  if (hours > 0) {
    if (secs > 0) {
      return t('common.duration.hoursMinutesSeconds', { hours, minutes, seconds: secs })
    }
    if (minutes > 0) {
      return t('common.duration.hoursMinutes', { hours, minutes })
    }
    return t('common.duration.hours', { value: hours })
  }
  if (minutes > 0) {
    if (secs > 0) {
      return t('common.duration.minutesSeconds', { minutes, seconds: secs })
    }
    return t('common.duration.minutes', { value: minutes })
  }
  return t('common.duration.seconds', { value: secs })
}

/**
 * 毫秒源（后端 `duration_ms` / `latency_ms` 口径）→ 用户可读耗时。
 *
 * 后端耗时普遍以毫秒暴露，展示前一律经此收束进「秒」体系（30ms → 0.03秒）——
 * 禁止在视图内自写 `` `${ms}ms` `` 或手写 `/1000` 换算。
 */
export const formatMilliseconds = (milliseconds: number, t: DurationTranslate): string =>
  formatDuration(Number(milliseconds) / 1000, t)
