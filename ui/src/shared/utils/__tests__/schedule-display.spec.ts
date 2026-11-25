import { describe, expect, it } from 'vitest'
import { formatScheduleFrequency } from '../schedule-display'

/** 只记录 key 与插值的 t，用于断言走的是哪条本地化分支。 */
const makeT = () => {
  const calls: Array<{ key: string, values?: Record<string, unknown> }> = []
  const t = (key: string, values?: Record<string, unknown>) => {
    calls.push({ key, values })
    return key
  }
  return { t, calls }
}

describe('formatScheduleFrequency：调度频率本地化', () => {
  it('单次任务：有 run_at 用 onceAt，无则用 once', () => {
    const { t, calls } = makeT()
    expect(formatScheduleFrequency({ trigger_type: 'once', run_at: 1_764_000_000 }, t)).toBe(
      'common.scheduleFreq.onceAt',
    )
    expect(calls[0].values?.time).toMatch(/\d{2}-\d{2} \d{2}:\d{2}/)

    const plain = makeT()
    expect(formatScheduleFrequency({ trigger_type: 'once', run_at: null }, plain.t)).toBe(
      'common.scheduleFreq.once',
    )
  })

  it('间隔任务按 unit 本地化（minute/hour/day/week/month）', () => {
    const minute = makeT()
    expect(
      formatScheduleFrequency(
        { trigger_type: 'interval', interval_config: { unit: 'minute', every: 2 } },
        minute.t,
      ),
    ).toBe('common.scheduleFreq.everyMinutes')
    expect(minute.calls[0].values).toEqual({ n: 2 })

    const hour = makeT()
    formatScheduleFrequency(
      { trigger_type: 'interval', interval_config: { unit: 'hour', every: 3, minutes: 5 } },
      hour.t,
    )
    expect(hour.calls[0].values).toEqual({ n: 3, minutes: '05' })

    const day = makeT()
    formatScheduleFrequency(
      { trigger_type: 'interval', interval_config: { unit: 'day', every: 1, hours: 9 } },
      day.t,
    )
    expect(day.calls[0].values).toEqual({ n: 1, time: '09:00' })

    const week = makeT()
    formatScheduleFrequency(
      { trigger_type: 'interval', interval_config: { unit: 'week', every: 1, day_of_week: 1 } },
      week.t,
    )
    expect(week.calls.map((c) => c.key)).toEqual([
      'common.weekday.1',
      'common.scheduleFreq.everyWeeks',
    ])

    const month = makeT()
    formatScheduleFrequency(
      { trigger_type: 'interval', interval_config: { unit: 'month', every: 2, day_of_month: 5 } },
      month.t,
    )
    expect(month.calls[0].values).toEqual({ n: 2, day: 5 })
  })

  it('cron 回退后端可读化，再回退公式；空任务返回空串', () => {
    const { t } = makeT()
    expect(
      formatScheduleFrequency({ trigger_type: 'cron', cron_humanized: '每周一 09:00' }, t),
    ).toBe('每周一 09:00')
    expect(
      formatScheduleFrequency({ trigger_type: 'cron', cron_expression: '0 9 * * 1' }, t),
    ).toBe('0 9 * * 1')
    expect(formatScheduleFrequency(null, t)).toBe('')
    expect(formatScheduleFrequency({}, t)).toBe('')
  })
})
