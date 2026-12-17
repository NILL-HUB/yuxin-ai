/**
 * 用户面工作日志行模型（Turn / Row 视图）。
 *
 * 唯一职责：把 `agent_progress` 进度条目投影成**按时间顺序排列的单行日志**。
 * 组件（`ChatWorkLog.vue` / `ChatWorkLogRow.vue`）只负责把行渲染成一行摘要与
 * 可展开详情，不在组件内按卡片类型重新分组或猜顺序。
 *
 * 契约：
 * - `kind` 来自后端进度载荷的 `row_kind`（实时流与历史回放由后端同一 helper 补齐）；
 * - 同一工具连续调用合并为一行（`repeat > 1`），状态按批内任一步失败/运行聚合；
 * - 思考 / 回忆 / 计划 / 工具 / 子任务全部按事件位置交错，不再把思考单独抽到时间线外；
 * - 子任务行内嵌子行（子代理明细），不再物化成多张独立卡片。
 */
import type { ProgressEntry } from './chat-progress'
import type { TaskProgressPayload } from './chat-stream'

export type WorkLogStatus = 'pending' | 'running' | 'success' | 'error' | 'cancelled'

export type WorkLogRow = {
  id: string
  seq: number
  turnId: string
  kind: string
  status: WorkLogStatus
  payload: TaskProgressPayload
  entries: ProgressEntry[]
  repeat: number
  durationMs: number
  position: number
  agentId?: string
  agentName?: string
  text?: string
  children: WorkLogRow[]
}

export type WorkLogRowOptions = {
  /** 所属轮次（历史回放为目标消息 id；实时流优先用载荷 turn_id） */
  turnId?: string
  /** 消息已停止/中断：仍未完成的步骤按已取消渲染 */
  stopped?: boolean
}

const VALID_STATUSES: WorkLogStatus[] = [
  'pending',
  'running',
  'success',
  'error',
  'cancelled',
]

const normalizeStatus = (raw: unknown): WorkLogStatus => {
  const value = String(raw || '')
  return (VALID_STATUSES as string[]).includes(value)
    ? (value as WorkLogStatus)
    : 'pending'
}

/** 同一进度载荷缺省 row_kind（本地构造或流内临时事件）时按后端同一规则归一。 */
const resolveRowKind = (payload: TaskProgressPayload): string => {
  const explicit = String(payload.row_kind || '').trim()
  if (explicit) return explicit
  const narrationKind = String(payload.narration?.kind || '').trim()
  if (['ask', 'thought', 'memory', 'plan'].includes(narrationKind)) {
    return narrationKind
  }
  if (payload.user_action?.type) return 'ask'
  const stage = String(payload.stage || '').trim()
  if (stage) return stage
  return 'progress'
}

const stepIdentity = (payload: TaskProgressPayload): string => {
  const label = String(payload.tool_label || payload.narration?.tool_label || '').trim()
  if (label) return `label:${label}`
  const name = String((payload as { tool?: string }).tool || '').trim()
  if (name) return `tool:${name}`
  return `key:${String(payload.event_id || '')}`
}

/**
 * 聚合状态优先级：运行中 > 待执行 > 失败 > 取消 > 成功。
 * 只要批内有一步失败，合并行就应显示失败（不能被最后一步成功覆盖）。
 */
const aggregateStatus = (
  statuses: WorkLogStatus[],
  fallback: WorkLogStatus = 'pending',
): WorkLogStatus => {
  if (!statuses.length) return fallback
  if (statuses.includes('running')) return 'running'
  if (statuses.includes('pending')) return 'pending'
  if (statuses.includes('error')) return 'error'
  if (statuses.includes('cancelled')) return 'cancelled'
  if (statuses.includes('success')) return 'success'
  return fallback
}

const entryStatus = (entry: ProgressEntry): WorkLogStatus =>
  normalizeStatus(entry.payload.status)

const rowDurationMs = (entries: ProgressEntry[]): number =>
  entries.reduce((total, entry) => {
    const raw = Number(entry.payload.duration_ms || 0)
    return total + (Number.isFinite(raw) && raw > 0 ? raw : 0)
  }, 0)

const buildFlatRows = (
  entries: ProgressEntry[],
  options: WorkLogRowOptions,
): WorkLogRow[] => {
  const rows: WorkLogRow[] = []
  let lastRow: WorkLogRow | null = null
  let lastToolIdentity = ''

  for (const entry of entries) {
    const payload = entry.payload
    const kind = resolveRowKind(payload)
    const stage = String(payload.stage || '')

    // 派发 / 子代理生命周期由外层聚合为 subagent 行，不在平面日志里重复出现。
    if (kind === 'dispatch' || kind === 'agent' || stage === 'dispatch' || stage === 'agent') {
      continue
    }

    // 无文本的 thought 事件在新 UI 里没有可展示内容（旧模板「接下来用 X」已退场），
    // 直接跳过，避免出现只有「思考」两个字的空行。
    if (kind === 'thought' && !String(payload.narration?.text || payload.text || '').trim()) {
      continue
    }

    if (kind === 'tool') {
      const identity = stepIdentity(payload)
      if (
        lastRow
        && lastRow.kind === 'tool'
        && lastToolIdentity === identity
      ) {
        lastRow.entries.push(entry)
        lastRow.repeat += 1
        lastRow.payload = payload
        lastRow.durationMs = rowDurationMs(lastRow.entries)
        continue
      }
      const row: WorkLogRow = {
        id: `tool:${String(payload.row_id || entry.key)}`,
        seq: 0,
        turnId: String(payload.turn_id || options.turnId || ''),
        kind: 'tool',
        status: normalizeStatus(payload.status),
        payload,
        entries: [entry],
        repeat: 1,
        durationMs: rowDurationMs([entry]),
        position: entry.position,
        children: [],
      }
      rows.push(row)
      lastRow = row
      lastToolIdentity = identity
      continue
    }

    const row: WorkLogRow = {
      id: `${kind}:${String(payload.row_id || entry.key)}`,
      seq: 0,
      turnId: String(payload.turn_id || options.turnId || ''),
      kind,
      status: normalizeStatus(payload.status),
      payload,
      entries: [entry],
      repeat: 1,
      durationMs: rowDurationMs([entry]),
      position: entry.position,
      children: [],
    }
    rows.push(row)
    lastRow = row
    lastToolIdentity = ''
  }

  return rows
}

type AgentGroup = {
  id: string
  name: string
  position: number
  entries: ProgressEntry[]
  metaEntries: ProgressEntry[]
}

const finalizeStatuses = (
  rows: WorkLogRow[],
  options: WorkLogRowOptions,
): void => {
  for (const row of rows) {
    if (row.kind === 'subagent') {
      const childStatuses = row.children.map((child) => child.status)
      row.status = aggregateStatus(
        [...row.entries.map(entryStatus), ...childStatuses].filter(Boolean),
        'pending',
      )
    } else {
      const status = aggregateStatus(row.entries.map(entryStatus), row.status)
      if (row.kind === 'tool' && status === 'error') {
        // 合并行展示失败那一步的摘要，避免状态是失败、摘要却来自成功步骤。
        const failed = [...row.entries].reverse().find((entry) => entryStatus(entry) === 'error')
        if (failed) row.payload = failed.payload
      }
      row.status = status
    }
    if (options.stopped && (row.status === 'running' || row.status === 'pending')) {
      row.status = 'cancelled'
    }
    // 子行也必须遵守停止终态
    for (const child of row.children) {
      if (options.stopped && (child.status === 'running' || child.status === 'pending')) {
        child.status = 'cancelled'
      }
    }
  }
}

/**
 * 把进度条目投影为 Turn / Row 工作日志行。
 *
 * - 输入应为 `collectProgressEntries` 产出的已合并、已按位置排序的条目；
 * - 输出按位置排序并赋予稳定 `seq`（从 1 开始）。
 */
export const buildWorkLogRows = (
  entries: ProgressEntry[],
  options: WorkLogRowOptions = {},
): WorkLogRow[] => {
  const groups = new Map<string, AgentGroup>()
  const mainEntries: ProgressEntry[] = []

  const ensureGroup = (agentId: string, position: number, name = ''): AgentGroup => {
    let group = groups.get(agentId)
    if (!group) {
      group = {
        id: agentId,
        name,
        position,
        entries: [],
        metaEntries: [],
      }
      groups.set(agentId, group)
    } else {
      if (!group.name && name) group.name = name
      group.position = Math.min(group.position, position)
    }
    return group
  }

  for (const entry of entries) {
    const payload = entry.payload
    const kind = resolveRowKind(payload)
    const stage = String(payload.stage || '')
    const agentId = String(payload.agent_id || '').trim()

    if (kind === 'dispatch' || stage === 'dispatch') {
      for (const agent of payload.agents || []) {
        const id = String(agent?.id || '').trim()
        if (!id) continue
        ensureGroup(id, entry.position, String(agent?.name || ''))
      }
      continue
    }

    if (agentId) {
      const group = ensureGroup(agentId, entry.position, String(payload.agent_name || ''))
      if (kind === 'agent' || stage === 'agent') {
        group.metaEntries.push(entry)
      } else {
        group.entries.push(entry)
      }
      continue
    }

    mainEntries.push(entry)
  }

  const mainRows = buildFlatRows(mainEntries, options)
  const subagentRows: WorkLogRow[] = []

  for (const group of groups.values()) {
    const children = buildFlatRows(group.entries, options)
    const latestPayload =
      group.metaEntries[group.metaEntries.length - 1]?.payload
      || group.entries[group.entries.length - 1]?.payload
      || ({
        stage: 'agent',
        status: 'pending',
        agent_id: group.id,
        agent_name: group.name,
      } as TaskProgressPayload)
    const text = [...group.metaEntries, ...group.entries]
      .reverse()
      .map((entry) => String(entry.payload.text || '').trim())
      .find(Boolean) || ''
    const row: WorkLogRow = {
      id: `subagent:${group.id}`,
      seq: 0,
      turnId: String(latestPayload.turn_id || options.turnId || ''),
      kind: 'subagent',
      status: 'pending',
      payload: latestPayload,
      entries: [...group.metaEntries, ...group.entries],
      repeat: 1,
      durationMs: children.reduce((total, child) => total + child.durationMs, 0),
      position: group.position,
      agentId: group.id,
      agentName: group.name || String(latestPayload.agent_name || ''),
      text,
      children,
    }
    subagentRows.push(row)
  }

  const rows = [...mainRows, ...subagentRows].sort(
    (left, right) => left.position - right.position,
  )
  finalizeStatuses(rows, options)
  rows.forEach((row, index) => {
    row.seq = index + 1
  })
  return rows
}
