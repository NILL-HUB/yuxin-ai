/**
 * 工作流组件库的纯展示工具：契约 diff 展开、迷你趋势柱高度。
 *
 * 与视图解耦、不读 DOM / 全局状态，便于单测。
 */

import type { WorkflowContractDiff } from '@/shared/services/admin-workflow-components'

export type ContractDiffRow = {
  kind: 'added' | 'removed'
  direction: 'input' | 'output'
  name: string
}

/** 契约 diff → 展示行：输入在前、输出在后；同类里新增在前、删除在后。 */
export const contractDiffRows = (diff?: WorkflowContractDiff | null): ContractDiffRow[] => {
  if (!diff) return []
  const rows: ContractDiffRow[] = []
  for (const name of diff.added_inputs || []) {
    rows.push({ kind: 'added', direction: 'input', name })
  }
  for (const name of diff.removed_inputs || []) {
    rows.push({ kind: 'removed', direction: 'input', name })
  }
  for (const name of diff.added_outputs || []) {
    rows.push({ kind: 'added', direction: 'output', name })
  }
  for (const name of diff.removed_outputs || []) {
    rows.push({ kind: 'removed', direction: 'output', name })
  }
  return rows
}

/** 迷你柱状图高度百分比：0 → 0；非零最低 8%，避免「有调用但看不见」。 */
export const sparkBarPercent = (value: number, max: number): number => {
  if (!Number.isFinite(value) || value <= 0) return 0
  if (!Number.isFinite(max) || max <= 0) return 0
  return Math.max(8, Math.round((value / max) * 100))
}

/** 一组趋势数据的最大值（空数组返回 0）。 */
export const maxOf = (values?: number[] | null): number =>
  (values || []).reduce((peak, value) => Math.max(peak, value), 0)

/** 某天的失败数（调用数 - 成功数，不出现负数）。 */
export const failuresOnDay = (calls: number, success: number): number =>
  Math.max(0, (calls || 0) - (success || 0))
