/**
 * 对话进度的数据装配（条目合并与运行汇总）。
 *
 * `agent_progress` 事件流 → 按 event_id 合并的进度条目 →（`work-log.ts` 投影为
 * 单行工作日志）→ 运行活动头部（状态 / 用时 / 步数）。
 *
 * 合并规则：同一 `progress.event_id` 只保留最后一条，但**按字段合并**而不是整体覆盖
 * （running → success/error 是原地更新；终态事件可能只带结果字段，命令/目录等
 * running 阶段已有的字段必须保留，否则卡片会「跑着跑着把命令丢了」）。
 * 落库后刷新时同一事件会有多行，DB 行 id 不同，只能靠载荷内 event_id 归组。
 */
import type { TaskProgressPayload } from './chat-stream'
import { parseTaskProgressPayload } from './chat-stream'

export type ProgressEntry = {
  key: string
  position: number
  payload: TaskProgressPayload
}

const STATUS_RANK: Record<string, number> = {
  pending: 0,
  running: 1,
  success: 2,
  error: 2,
  cancelled: 2,
}

const statusRank = (status?: string) => STATUS_RANK[String(status || '')] ?? 0

/** 同一 event_id 的字段级合并：后到事件只覆盖它实际携带的字段。 */
export const mergeProgressPayload = (
  previous: TaskProgressPayload,
  next: TaskProgressPayload,
): TaskProgressPayload => {
  const merged = { ...previous, ...next }
  // 明确「没有值的字段不覆盖」：避免终态把 running 阶段的命令/输出等抹掉
  for (const key of Object.keys(next) as Array<keyof TaskProgressPayload>) {
    if (next[key] === undefined || next[key] === null || next[key] === '') {
      const previousValue = previous[key]
      if (previousValue !== undefined) merged[key] = previousValue as never
    }
  }
  // 异步思考摘要可能先发后至：同一 event_id 只接受 revision 更高的叙述，
  // 避免旧摘要覆盖新摘要（主链路的 running/success revision=0）。
  const previousRevision = Number(previous.narration?.revision || 0)
  const nextRevision = Number(next.narration?.revision || 0)
  if (next.narration && previousRevision > nextRevision) {
    merged.narration = previous.narration
  }
  // 终态优先：历史落库行可能乱序（success 在前、重复的 running 行在后），
  // 按 position 后写会覆盖成 running，刷新后永远转圈。已成功的步骤不得被
  // 迟到的 running/pending 覆盖。
  if (statusRank(previous.status) > statusRank(merged.status)) {
    merged.status = previous.status
  }
  if (
    previous.narration &&
    statusRank(previous.narration.status) > statusRank(merged.narration?.status)
  ) {
    merged.narration = { ...(merged.narration || {}), status: previous.narration.status }
  }
  if (Array.isArray(previous.steps) && Array.isArray(merged.steps)) {
    merged.steps = merged.steps.map((step, index) => {
      const prev = previous.steps?.[index]
      if (prev && statusRank(prev.status) > statusRank(step?.status)) {
        return { ...step, status: prev.status }
      }
      return step
    })
  }
  return merged
}

export type ProgressRenderOptions = {
  /** 消息已停止/中断：仍在 running/pending 的步骤按 cancelled 渲染，避免永远转圈 */
  stopped?: boolean
}

const STOPPABLE_STATUSES = new Set(['running', 'pending'])

const markEntryStopped = (entry: ProgressEntry): ProgressEntry => {
  const payload = entry.payload
  const rawStatus = String(payload.status || '')
  const steps = Array.isArray(payload.steps)
    ? payload.steps.map((step) =>
        STOPPABLE_STATUSES.has(String(step?.status || ''))
          ? { ...step, status: 'cancelled' }
          : step,
      )
    : payload.steps
  const status = STOPPABLE_STATUSES.has(rawStatus) ? 'cancelled' : payload.status
  const narration =
    payload.narration && typeof payload.narration === 'object'
      ? { ...payload.narration, status: 'cancelled' }
      : payload.narration
  if (status === payload.status && steps === payload.steps && narration === payload.narration) {
    return entry
  }
  return { ...entry, payload: { ...payload, status, steps, narration } }
}

/** 从 thought 列表收集进度条目（按 event_id 合并同一事件的多行，按位置排序）。 */
export const collectProgressEntries = (
  thoughts: Array<Record<string, unknown>>,
  options: ProgressRenderOptions = {},
): ProgressEntry[] => {
  const byKey = new Map<string, ProgressEntry>()
  thoughts.forEach((thought, index) => {
    const payload = parseTaskProgressPayload(thought)
    if (!payload) return
    const key = String(payload.event_id || thought.id || `progress-${index}`)
    const position = Number(thought.position ?? index)
    const existing = byKey.get(key)
    if (!existing) {
      byKey.set(key, { key, position, payload })
      return
    }
    if (position >= existing.position) {
      byKey.set(key, {
        key,
        position,
        payload: mergeProgressPayload(existing.payload, payload),
      })
    }
  })
  const entries = [...byKey.values()].sort((left, right) => left.position - right.position)
  return options.stopped ? entries.map(markEntryStopped) : entries
}

export type RunActivityStatus = 'running' | 'completed' | 'stopped' | 'failed'

export type RunActivity = {
  status: RunActivityStatus
  /** 整轮耗时（秒）；0 表示暂无数据 */
  durationSeconds: number
  /** 主时间线步骤数（合并同类前的事件条目数） */
  stepCount: number
  /** 工具调用条目数 */
  toolCount: number
  /** 完成摘要（优先最终回答首段，否则最后一条叙述摘要） */
  summary: string
}

/**
 * 一轮 run 的活动汇总（工作日志头部）：
 * 状态（进行中/已完成/已停止/失败）+ 用时 + 步骤数 + 摘要。
 *
 * 数据全部来自既有事件与消息字段：`loading`/`stopped`/`latency`（消息已记录整轮
 * 秒数）+ 进度条目的状态；不新增后端字段。
 */
export const buildRunActivity = (
  entries: ProgressEntry[],
  options: {
    loading?: boolean
    stopped?: boolean
    latency?: number
    summary?: string
  } = {},
): RunActivity => {
  const stepEntries = entries.filter((entry) =>
    ['tool', 'subagent'].includes(String(entry.payload.stage)),
  )
  const toolEntries = stepEntries.filter(
    (entry) => String(entry.payload.stage) === 'tool',
  )
  const hasError = entries.some((entry) => {
    const status = String(entry.payload.status || '')
    const narrationStatus = String(entry.payload.narration?.status || '')
    return status === 'error' || narrationStatus === 'error'
  })

  let status: RunActivityStatus
  if (options.stopped) status = 'stopped'
  else if (options.loading) status = 'running'
  else if (hasError) status = 'failed'
  else status = 'completed'

  let summary = String(options.summary || '').trim()
  if (!summary) {
    for (let i = entries.length - 1; i >= 0; i -= 1) {
      const payload = entries[i].payload
      const narration = (payload.narration || {}) as Record<string, unknown>
      const candidate = String(
        narration.summary || narration.text || payload.tool_label || '',
      ).trim()
      if (candidate) {
        summary = candidate
        break
      }
    }
  }

  const duration = Number(options.latency || 0)
  return {
    status,
    durationSeconds: Number.isFinite(duration) && duration > 0 ? duration : 0,
    stepCount: stepEntries.length,
    toolCount: toolEntries.length,
    summary: summary.length > 160 ? `${summary.slice(0, 160)}…` : summary,
  }
}

/** 秒 → 「1小时 2分钟 3秒」。 */
export const formatRunDuration = (
  seconds: number,
  t: (key: string, params?: Record<string, unknown>) => string,
): string => {
  const total = Math.max(0, Math.floor(seconds))
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const secs = total % 60
  const parts: string[] = []
  if (hours > 0) parts.push(`${hours}${t('chat.duration.hours')}`)
  if (minutes > 0) parts.push(`${minutes}${t('chat.duration.minutes')}`)
  if (secs > 0 || !parts.length) parts.push(`${secs}${t('chat.duration.seconds')}`)
  return parts.join(' ')
}
