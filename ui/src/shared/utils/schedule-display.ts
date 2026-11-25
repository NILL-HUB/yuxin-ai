/**
 * 定时任务频率文案（单一权威）：按当前语言格式化，不直接展示后端中文描述。
 *
 * 背景（2026-11-25 前端 QC）：英文界面里定时任务卡仍显示「每 2 分钟」——
 * `cron_humanized` 是后端生成的中文串，前端直出导致中英混排。这里优先用
 * 结构化字段（trigger_type + interval_config + run_at）本地化；cron 这类无法
 * 结构化表达的场景才回退后端描述。
 */
import { formatTimestampShort } from './time-formatter'

export type ScheduleFrequencySource = {
  trigger_type?: string
  interval_config?: Record<string, number | string> | null
  cron_humanized?: string
  cron_expression?: string
  run_at?: number | string | null
}

type Translate = (key: string, values?: Record<string, unknown>) => string

const pad2 = (value: unknown): string => String(Number(value) || 0).padStart(2, '0')

/** 秒级时间戳/ISO 字符串 → MM-DD HH:mm（统一 UTC+8 展示口径）。 */
const formatRunAt = (value: number | string | null | undefined): string => {
  if (value === null || value === undefined || value === '') return ''
  if (typeof value === 'number') return formatTimestampShort(value)
  const ms = Date.parse(value)
  if (Number.isNaN(ms)) return ''
  return formatTimestampShort(Math.floor(ms / 1000))
}

/**
 * 任务频率文案：interval/once 本地化，cron 回退后端可读化（再退公式）。
 */
export const formatScheduleFrequency = (
  task: ScheduleFrequencySource | null | undefined,
  t: Translate,
): string => {
  if (!task) return ''
  const trigger = String(task.trigger_type || 'cron')
  if (trigger === 'once') {
    const time = formatRunAt(task.run_at)
    return time ? t('common.scheduleFreq.onceAt', { time }) : t('common.scheduleFreq.once')
  }
  if (trigger === 'interval') {
    const config = (task.interval_config || {}) as Record<string, number | string>
    const unit = String(config.unit || '').toLowerCase()
    const every = Number(config.every || 1) || 1
    if (unit === 'month') {
      return t('common.scheduleFreq.everyMonths', {
        n: every,
        day: Number(config.day_of_month || 1),
      })
    }
    if (unit === 'week') {
      const dayOfWeek = Math.min(Math.max(Number(config.day_of_week || 1), 1), 7)
      return t('common.scheduleFreq.everyWeeks', {
        n: every,
        weekday: t(`common.weekday.${dayOfWeek}`),
      })
    }
    if (unit === 'day') {
      return t('common.scheduleFreq.everyDays', {
        n: every,
        time: `${pad2(config.hours)}:00`,
      })
    }
    if (unit === 'hour') {
      return t('common.scheduleFreq.everyHours', {
        n: every,
        minutes: pad2(config.minutes),
      })
    }
    if (unit === 'minute') {
      return t('common.scheduleFreq.everyMinutes', { n: every })
    }
  }
  // cron（或缺失结构化字段）：回退后端中文可读化，再退公式
  return String(task.cron_humanized || task.cron_expression || '')
}
