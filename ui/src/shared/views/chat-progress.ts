/**
 * 对话进度的数据装配（单一权威）。
 *
 * `agent_progress` 事件流 → 可渲染的进度分组（任务清单 / 工具步骤 / 子代理卡片）。
 * 组件层（`ChatProgressCards.vue`）只负责渲染，归组与合并逻辑集中在此，便于测试与复用。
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

export type ChatAgentCardData = {
  id: string
  name: string
  status: string
  text: string
  details: ProgressEntry[]
}

export type GroupedProgress = {
  planEntries: ProgressEntry[]
  mainStepEntries: ProgressEntry[]
  agentCards: ChatAgentCardData[]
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
  // 按 position 后写会覆盖成 running，刷新后卡片永远转圈。已成功的步骤不得被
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

const isAgentScoped = (entry: ProgressEntry) =>
  ['tool', 'subagent'].includes(String(entry.payload.stage)) &&
  String(entry.payload.agent_id || '') !== ''

/** 把进度条目按 stage 归组：任务清单 / 记忆 / 主智能体步骤 / 子代理卡片。 */
export const groupProgressEntries = (
  entries: ProgressEntry[],
  options: ProgressRenderOptions = {},
): GroupedProgress => {
  const planEntries = entries.filter(
    (entry) => entry.payload.stage === 'plan' && (entry.payload.steps || []).length > 0,
  )
  const mainStepEntries = entries.filter(
    (entry) =>
      ['tool', 'subagent'].includes(String(entry.payload.stage)) &&
      String(entry.payload.agent_id || '') === '',
  )

  const cards = new Map<string, ChatAgentCardData>()
  const dispatch = [...entries].reverse().find((entry) => entry.payload.stage === 'dispatch')
  const roster = [...(dispatch?.payload.agents || [])].sort(
    (left, right) => Number(left?.order ?? 0) - Number(right?.order ?? 0),
  )
  roster.forEach((agent, index) => {
    const id = String(agent?.id || `agent-${index}`)
    cards.set(id, { id, name: String(agent?.name || ''), status: 'pending', text: '', details: [] })
  })

  for (const entry of entries) {
    if (entry.payload.stage !== 'agent') continue
    const id = String(entry.payload.agent_id || '')
    if (!id) continue
    const existing = cards.get(id) || { id, name: '', status: 'pending', text: '', details: [] }
    cards.set(id, {
      ...existing,
      name: existing.name || String(entry.payload.agent_name || ''),
      status: String(entry.payload.status || existing.status),
      text: String(entry.payload.text || existing.text || ''),
    })
  }

  for (const entry of entries.filter(isAgentScoped)) {
    const agentId = String(entry.payload.agent_id || '')
    let card = cards.get(agentId)
    if (!card) {
      // 子会话镜像（2026-11-23）：子代理跑在独立子会话里，主会话没有 dispatch
      // roster；镜像过来的进度带 agent_id 但没有预建卡片——按 id 动态建卡，
      // 否则这些步骤会被静默丢弃，用户在主会话看不到子代理在干什么。
      card = {
        id: agentId,
        name: String(entry.payload.agent_name || ''),
        status: String(entry.payload.status || 'running'),
        text: '',
        details: [],
      }
      cards.set(agentId, card)
    }
    card.details.push(entry)
    // 只有「动态建卡」（无 dispatch roster 的子会话镜像）才用明细状态初始化；
    // roster/agent 事件维护的卡片，状态以 stage=agent 事件为准，不被明细覆盖。
    if (!card.text && entry.payload.narration && typeof entry.payload.narration === 'object') {
      const text = String((entry.payload.narration as { text?: string }).text || '')
      if (text) card.text = text
    }
  }

  const agentCards = [...cards.values()]
  if (options.stopped) {
    for (const card of agentCards) {
      if (card.status === 'running' || card.status === 'pending') {
        card.status = 'cancelled'
      }
    }
  }
  return {
    planEntries,
    mainStepEntries,
    agentCards,
  }
}

/**
 * 连续同类步骤归并（可读性，2026-11-23 用户反馈）。
 *
 * 问题：一次剪辑任务会连续产生 30 次「查看知识库素材」、9 次「视频分析」，
 * 逐条渲染会刷屏，用户完全看不出小钰在干什么、进度到哪。
 *
 * 规则：只有**紧邻**且同一工具（tool_label/工具名相同）的步骤才合并；
 * 合并组用最后一条的状态与摘要（它代表该批次的最终结果），并记录次数。
 * 不跨工具合并——否则「查素材 → 剪辑 → 再查素材」会被压成一条，看不懂顺序。
 */
export type MergedMainStep = {
  key: string
  payload: TaskProgressPayload
  entries: ProgressEntry[]
  repeat: number
}

const stepIdentity = (payload: TaskProgressPayload): string => {
  const label = String(payload.tool_label || '').trim()
  if (label) return `label:${label}`
  const name = String((payload as { tool?: string }).tool || '').trim()
  return name ? `tool:${name}` : `key:${String(payload.event_id || '')}`
}

export const mergeConsecutiveSteps = (
  entries: ProgressEntry[],
): MergedMainStep[] => {
  const merged: MergedMainStep[] = []
  for (const entry of entries) {
    const identity = stepIdentity(entry.payload)
    const last = merged[merged.length - 1]
    if (last && stepIdentity(last.payload) === identity) {
      last.entries.push(entry)
      last.repeat += 1
      // 以最后一条的状态/摘要为准（该批次最新进展）
      last.payload = { ...last.payload, ...entry.payload }
      last.key = entry.key
      continue
    }
    merged.push({ key: entry.key, payload: entry.payload, entries: [entry], repeat: 1 })
  }
  return merged
}

/** 时间线条目：叙述段 / 计划卡 / 工具步骤（已合并同名）/ 子代理卡位置。 */
export type ProgressTimelineItem =
  | { type: 'narration'; key: string; entries: ProgressEntry[] }
  | { type: 'plan'; key: string; payload: ProgressEntry['payload'] }
  | { type: 'step'; key: string; payload: ProgressEntry['payload']; repeat: number; entry: ProgressEntry }

/**
 * 按**时间顺序**把叙述与工具步骤混排成一条时间线（2026-11-24 用户反馈）。
 *
 * 此前是「一层叙述（含工具行）+ 一层步骤卡」两次渲染，同一批工具出现两份；
 * 现在：叙述只保留思考/记忆/计划/汇报（不含 tool），工具只由步骤卡承载，
 * 两者按 progression 顺序交替，读起来就是一条工作记录。
 *
 * 规则：
 * - 连续叙述合并成一段（同一段只显示一次「过程」标题）；
 * - 连续同名工具合并为一条并计 repeat（复用 stepIdentity）；
 * - 计划卡按 event_id 就地更新（后续 plan 帧替换前一条，不重复出现）；
 * - agent 归属的进度由子代理卡承载，不进时间线（避免主/子两份）。
 */
export const buildProgressTimeline = (
  entries: ProgressEntry[],
): ProgressTimelineItem[] => {
  const items: ProgressTimelineItem[] = []
  let narrationRun: ProgressEntry[] = []
  let lastStep: { entry: ProgressEntry; repeat: number; identity: string } | null = null
  const planIndex = new Map<string, number>()

  const flushNarration = () => {
    if (!narrationRun.length) return
    items.push({
      type: 'narration',
      key: `narration:${narrationRun[0].key}`,
      entries: narrationRun,
    })
    narrationRun = []
  }
  const flushStep = () => {
    if (!lastStep) return
    items.push({
      type: 'step',
      key: `step:${lastStep.entry.key}`,
      payload: lastStep.entry.payload,
      repeat: lastStep.repeat,
      entry: lastStep.entry,
    })
    lastStep = null
  }

  for (const entry of entries) {
    const payload = entry.payload
    const stage = String(payload.stage || '')
    const agentId = String(payload.agent_id || '')
    const narration = payload.narration as { kind?: string } | undefined
    const kind = String(narration?.kind || '')
    const hasPlan = stage === 'plan' && (payload.steps || []).length > 0

    if (hasPlan) {
      flushStep()
      flushNarration()
      const planKey = String(payload.event_id || entry.key)
      const existing = planIndex.get(planKey)
      if (existing !== undefined) {
        // 同一计划的更新帧：就地替换，保持首次出现的位置
        items[existing] = { type: 'plan', key: `plan:${planKey}`, payload }
      } else {
        planIndex.set(planKey, items.length)
        items.push({ type: 'plan', key: `plan:${planKey}`, payload })
      }
      continue
    }

    if (kind && kind !== 'tool' && kind !== 'thought') {
      flushStep()
      narrationRun.push(entry)
      continue
    }

    if ((stage === 'tool' || stage === 'subagent') && !agentId) {
      flushNarration()
      const identity = stepIdentity(payload)
      if (lastStep && lastStep.identity === identity) {
        lastStep = {
          entry,
          repeat: lastStep.repeat + 1,
          identity,
        }
      } else {
        flushStep()
        lastStep = { entry, repeat: 1, identity }
      }
      continue
    }
    // 其它（子代理归属/未知阶段）不进入主时间线
  }

  flushStep()
  flushNarration()
  return items
}

// ── 思考行与运行活动（ZCode 风格，2026-11-28）──────────────────────────────

/**
 * 思考行：`agent_progress` 里 narration.kind=thought 的条目（模型前言/推理摘要，
 * 以及规划阶段的「先理一下需求」）。它们在时间线里被拆成独立的 reasoning 行，
 * 折叠展示「思考中 / 思考了 N 秒」，不和技术细节混在一起。
 */
export const extractReasoningEntries = (entries: ProgressEntry[]): ProgressEntry[] =>
  entries.filter(
    (entry) => String(entry.payload.narration?.kind || '') === 'thought',
  )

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
 * 一轮 run 的活动汇总（ZCode 的 activity capsule 口径）：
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

/** 秒 → 「1小时 2分钟 3秒」（与 ZCode 的 duration 文案同口径）。 */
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
