import { describe, expect, it } from 'vitest'
import {
  findWorkflowOutputs,
  isTerminalNodeEvent,
  sumWorkflowLatency,
  sumWorkflowToolLatency,
  type DebugNodeResult,
} from '@/shared/workflow-editor/utils/debug-metrics'

// 与后端 GraphEngine node_finished/node_failed 载荷同构（扁平字段）
const mockNodeResults: DebugNodeResult[] = [
  {
    node_id: 'n1',
    node_type: 'start',
    title: '开始',
    outputs: null,
    elapsed_time: 0.12,
  },
  {
    node_id: 'n2',
    node_type: 'tool',
    title: '工具节点',
    outputs: { query: 'weather' },
    elapsed_time: 0.35,
  },
  {
    node_id: 'n3',
    node_type: 'end',
    title: '结束',
    outputs: { text: 'done' },
    elapsed_time: 0.18,
  },
]

describe('debug-metrics', () => {
  it('returns end node outputs', () => {
    expect(findWorkflowOutputs(mockNodeResults)).toEqual({ text: 'done' })
  })

  it('returns null when end node is missing', () => {
    const withoutEnd = mockNodeResults.filter((item) => item.node_type !== 'end')
    expect(findWorkflowOutputs(withoutEnd)).toBeNull()
  })

  it('returns null when no node result exists', () => {
    expect(findWorkflowOutputs([])).toBeNull()
  })

  it('sums all node latency', () => {
    expect(sumWorkflowLatency(mockNodeResults)).toBeCloseTo(0.65)
  })

  it('sums only tool node latency', () => {
    expect(sumWorkflowToolLatency(mockNodeResults)).toBeCloseTo(0.35)
  })

  it('treats missing elapsed_time as zero instead of NaN', () => {
    const results: DebugNodeResult[] = [
      { node_type: 'start', outputs: null },
      { node_type: 'end', outputs: 'ok', elapsed_time: 0.2 },
    ]
    expect(sumWorkflowLatency(results)).toBeCloseTo(0.2)
  })

  it('only node_finished/node_failed carry node results', () => {
    expect(isTerminalNodeEvent('node_finished')).toBe(true)
    expect(isTerminalNodeEvent('node_failed')).toBe(true)
    expect(isTerminalNodeEvent('workflow_started')).toBe(false)
    expect(isTerminalNodeEvent('workflow_finished')).toBe(false)
    expect(isTerminalNodeEvent(undefined)).toBe(false)
  })
})
