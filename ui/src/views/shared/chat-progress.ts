/**
 * 对话进度的数据装配（单一权威）。
 *
 * `agent_progress` 事件流 → 可渲染的进度分组（任务清单 / 工具步骤 / 子代理卡片）。
 * 组件层（`ChatProgressCards.vue`）只负责渲染，归组与合并逻辑集中在此，便于测试与复用。
 *
 * 合并规则：同一 `progress.event_id` 只保留最后一条（running → success/error 是原地更新；
 * 落库后刷新时同一事件会有多行，DB 行 id 不同，只能靠载荷内 event_id 归组）。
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
    if (!existing || position >= existing.position) {
      byKey.set(key, { key, position, payload })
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
