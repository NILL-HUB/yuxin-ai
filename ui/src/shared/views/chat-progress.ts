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
  memoryEntries: ProgressEntry[]
  mainStepEntries: ProgressEntry[]
  agentCards: ChatAgentCardData[]
}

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
  return merged
}

/** 从 thought 列表收集进度条目（按 event_id 合并同一事件的多行，按位置排序）。 */
export const collectProgressEntries = (
  thoughts: Array<Record<string, unknown>>,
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
  return [...byKey.values()].sort((left, right) => left.position - right.position)
}

const isAgentScoped = (entry: ProgressEntry) =>
  ['tool', 'subagent'].includes(String(entry.payload.stage)) &&
  String(entry.payload.agent_id || '') !== ''

/** 把进度条目按 stage 归组：任务清单 / 记忆 / 主智能体步骤 / 子代理卡片。 */
export const groupProgressEntries = (entries: ProgressEntry[]): GroupedProgress => {
  const planEntries = entries.filter(
    (entry) => entry.payload.stage === 'plan' && (entry.payload.steps || []).length > 0,
  )
  const memoryEntries = entries.filter((entry) => entry.payload.stage === 'memory')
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
    const card = cards.get(String(entry.payload.agent_id || ''))
    if (!card) continue
    card.details.push(entry)
  }

  return {
    planEntries,
    memoryEntries,
    mainStepEntries,
    agentCards: [...cards.values()],
  }
}
