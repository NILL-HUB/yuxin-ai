import { describe, expect, it } from 'vitest'
import {
  contractDiffRows,
  failuresOnDay,
  maxOf,
  sparkBarPercent,
} from '../workflow-component-metrics'

describe('contractDiffRows', () => {
  it('按输入→输出、新增→删除顺序展开', () => {
    const rows = contractDiffRows({
      added_inputs: ['aspect'],
      removed_inputs: ['msg'],
      added_outputs: ['report'],
      removed_outputs: ['answer'],
    })

    expect(rows).toEqual([
      { kind: 'added', direction: 'input', name: 'aspect' },
      { kind: 'removed', direction: 'input', name: 'msg' },
      { kind: 'added', direction: 'output', name: 'report' },
      { kind: 'removed', direction: 'output', name: 'answer' },
    ])
  })

  it('空值返回空数组', () => {
    expect(contractDiffRows(null)).toEqual([])
    expect(contractDiffRows(undefined)).toEqual([])
  })
})

describe('sparkBarPercent', () => {
  it('按最大值比例取整，0 保持 0', () => {
    expect(sparkBarPercent(0, 10)).toBe(0)
    expect(sparkBarPercent(5, 10)).toBe(50)
    expect(sparkBarPercent(10, 10)).toBe(100)
  })

  it('非零最小值不低于 8%，避免看不见', () => {
    expect(sparkBarPercent(1, 1000)).toBe(8)
  })

  it('异常输入返回 0', () => {
    expect(sparkBarPercent(3, 0)).toBe(0)
    expect(sparkBarPercent(Number.NaN, 10)).toBe(0)
  })
})

describe('maxOf / failuresOnDay', () => {
  it('取趋势峰值', () => {
    expect(maxOf([0, 3, 8, 2])).toBe(8)
    expect(maxOf([])).toBe(0)
    expect(maxOf(null)).toBe(0)
  })

  it('失败数不为负', () => {
    expect(failuresOnDay(10, 8)).toBe(2)
    expect(failuresOnDay(3, 5)).toBe(0)
  })
})
