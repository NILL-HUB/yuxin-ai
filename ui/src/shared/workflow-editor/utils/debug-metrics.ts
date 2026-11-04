/**
 * 工作流调试事件结果（与后端 GraphEngine `node_finished` / `node_failed` 载荷同构）。
 *
 * 唯一的权威结构：后端 `api/internal/core/workflow/graph_engine.py` 的 `_emit_event`
 * 直接推送扁平字段（node_id / node_type / title / inputs / outputs / elapsed_time /
 * error），前端禁止再假设存在 `node_data` 嵌套层——历史缺陷即因按嵌套结构读取，
 * `findWorkflowOutputs` 抛 TypeError 导致「输出」页签整块渲染失败变空白。
 */
export type DebugNodeResult = {
  node_id?: string
  node_type: string
  title?: string
  inputs?: unknown
  outputs: unknown
  elapsed_time?: number
  error?: string
}

/** 是否为节点终态事件（只有终态事件带可展示的节点结果）。 */
export const isTerminalNodeEvent = (event?: string): boolean =>
  event === 'node_finished' || event === 'node_failed'

export const findWorkflowOutputs = (nodeResults: DebugNodeResult[]): unknown => {
  const endNodeResult = nodeResults.find((item) => item.node_type === 'end')
  return endNodeResult ? endNodeResult.outputs : null
}

export const sumWorkflowLatency = (nodeResults: DebugNodeResult[]): number => {
  return nodeResults.reduce((total, item) => total + (Number(item.elapsed_time) || 0), 0)
}

export const sumWorkflowToolLatency = (nodeResults: DebugNodeResult[]): number => {
  return nodeResults.reduce((total, item) => {
    if (item.node_type === 'tool') {
      return total + (Number(item.elapsed_time) || 0)
    }
    return total
  }, 0)
}
