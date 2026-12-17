import { describe, expect, it } from 'vitest'
import { QueueEvent } from '@/shared/config'
import { collectProgressEntries } from '../chat-progress'
import { buildWorkLogRows } from '../work-log'

const progressThought = (
  id: string,
  progress: Record<string, unknown>,
  position = 0,
) => ({
  id,
  position,
  event: QueueEvent.agentProgress,
  tool_input: { progress: { event_id: id, row_id: id, row_kind: progress.row_kind, ...progress } },
})

const rowsOf = (
  thoughts: Array<Record<string, unknown>>,
  options: { stopped?: boolean; turnId?: string } = {},
) => buildWorkLogRows(collectProgressEntries(thoughts), options)

describe('work-log 行模型', () => {
  it('keeps thought / tool / memory rows in chronological order', () => {
    const rows = rowsOf([
      progressThought('thought-1', {
        stage: 'thought',
        status: 'success',
        turn_id: 'turn-1',
        row_kind: 'thought',
        narration: { kind: 'thought', status: 'success', text: '我先查一下资料' },
      }, 1),
      progressThought('tool-1', {
        stage: 'tool',
        status: 'success',
        turn_id: 'turn-1',
        row_kind: 'tool',
        tool_label: '网页搜索',
        summary: '找到 3 条结果',
        duration_ms: 1200,
      }, 2),
      progressThought('memory-1', {
        stage: 'memory',
        status: 'success',
        turn_id: 'turn-1',
        row_kind: 'memory',
        narration: { kind: 'memory', status: 'success', memory_items: ['偏好简洁周报', '关注 AI'] },
      }, 3),
    ])

    expect(rows.map((row) => row.kind)).toEqual(['thought', 'tool', 'memory'])
    expect(rows.map((row) => row.seq)).toEqual([1, 2, 3])
    expect(rows.every((row) => row.turnId === 'turn-1')).toBe(true)
    expect(rows[0].id).toBe('thought:thought-1')
    expect(rows[1].payload.summary).toBe('找到 3 条结果')
  })

  it('merges consecutive same-tool rows and aggregates failures without losing the failing summary', () => {
    const rows = rowsOf([
      progressThought('search-1', {
        stage: 'tool',
        status: 'error',
        row_kind: 'tool',
        tool_label: '统一网页搜索',
        summary: '搜索服务暂时不可用',
        duration_ms: 1200,
      }, 1),
      progressThought('search-2', {
        stage: 'tool',
        status: 'success',
        row_kind: 'tool',
        tool_label: '统一网页搜索',
        summary: '找到 2 条结果',
        duration_ms: 1800,
      }, 2),
    ])

    expect(rows).toHaveLength(1)
    expect(rows[0].repeat).toBe(2)
    expect(rows[0].durationMs).toBe(3000)
    expect(rows[0].status).toBe('error')
    expect(rows[0].payload.summary).toBe('搜索服务暂时不可用')
  })

  it('does not merge the same tool across a non-tool row', () => {
    const rows = rowsOf([
      progressThought('search-1', { stage: 'tool', status: 'success', row_kind: 'tool', tool_label: '网页搜索' }, 1),
      progressThought('thought-2', { stage: 'thought', status: 'success', row_kind: 'thought', narration: { kind: 'thought', text: '换个方式' } }, 2),
      progressThought('search-2', { stage: 'tool', status: 'success', row_kind: 'tool', tool_label: '网页搜索' }, 3),
    ])

    expect(rows.map((row) => row.kind)).toEqual(['tool', 'thought', 'tool'])
  })

  it('renders plan and ask rows with the backend row_kind contract', () => {
    const rows = rowsOf([
      progressThought('plan-1', {
        stage: 'plan',
        status: 'success',
        row_kind: 'plan',
        steps: [{ text: '查资料', status: 'success' }, { text: '写总结', status: 'running' }],
      }, 1),
      progressThought('ask-1', {
        stage: 'tool',
        status: 'running',
        row_kind: 'ask',
        user_action: { type: 'clarify', question: '查哪一个平台？', options: ['官网', '文档'] },
      }, 2),
    ])

    expect(rows).toHaveLength(2)
    expect(rows[0].kind).toBe('plan')
    expect(rows[1].kind).toBe('ask')
    expect(rows[1].payload.user_action?.question).toBe('查哪一个平台？')
  })

  it('groups agent-scoped entries under one subagent row with nested child rows', () => {
    const rows = rowsOf([
      progressThought('dispatch-1', {
        stage: 'dispatch',
        status: 'success',
        row_kind: 'dispatch',
        agents: [{ id: 'agent-1', name: '资料检索', order: 0 }],
      }, 1),
      progressThought('agent-1', {
        stage: 'agent',
        status: 'running',
        row_kind: 'agent',
        agent_id: 'agent-1',
        agent_name: '资料检索',
      }, 2),
      progressThought('agent-tool-1', {
        stage: 'tool',
        status: 'success',
        row_kind: 'tool',
        agent_id: 'agent-1',
        tool_label: '统一网页搜索',
        summary: '找到 2 条结果',
      }, 3),
      progressThought('main-tool-1', {
        stage: 'tool',
        status: 'running',
        row_kind: 'tool',
        tool_label: '网页内容提取',
      }, 4),
    ])

    expect(rows).toHaveLength(2)
    expect(rows[0].kind).toBe('subagent')
    expect(rows[0].agentName).toBe('资料检索')
    expect(rows[0].status).toBe('running')
    expect(rows[0].children).toHaveLength(1)
    expect(rows[0].children[0]).toMatchObject({ kind: 'tool', status: 'success' })
    expect(rows[1]).toMatchObject({ kind: 'tool', status: 'running' })
  })

  it('marks unfinished rows cancelled when the message is stopped', () => {
    const rows = rowsOf([
      progressThought('tool-1', { stage: 'tool', status: 'running', row_kind: 'tool', tool_label: '知识库检索' }, 1),
    ], { stopped: true })

    expect(rows[0].status).toBe('cancelled')
  })

  it('skips thought rows without any displayable text', () => {
    const rows = rowsOf([
      progressThought('thought-empty', {
        stage: 'thought',
        status: 'success',
        row_kind: 'thought',
        narration: { kind: 'thought', status: 'success', text: '' },
      }, 1),
      progressThought('thought-text', {
        stage: 'thought',
        status: 'success',
        row_kind: 'thought',
        narration: { kind: 'thought', status: 'success', text: '换个方式再找找' },
      }, 2),
    ])

    expect(rows).toHaveLength(1)
    expect(rows[0].payload.narration?.text).toBe('换个方式再找找')
  })

  it('uses the turnId option when payload lacks turn_id', () => {
    const rows = rowsOf([
      progressThought('tool-1', { stage: 'tool', status: 'success', row_kind: 'tool', tool_label: '知识库检索' }, 1),
    ], { turnId: 'message-9' })

    expect(rows[0].turnId).toBe('message-9')
  })
})
