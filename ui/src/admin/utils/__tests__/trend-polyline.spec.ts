import { describe, expect, it } from 'vitest'
import { buildTrendPolyline, toFiniteNumber } from '@/admin/utils/trend-polyline'

const OPTIONS = { width: 640, height: 160, padX: 8, padY: 16 }

/** 从 points 串里取出所有坐标数字，用于断言"只含合法数字"。 */
const numbersOf = (points: string) =>
  points
    .split(/[,\s]+/)
    .filter((token) => token.length > 0)

describe('toFiniteNumber', () => {
  it('把非数字一律归 0', () => {
    expect(toFiniteNumber(undefined)).toBe(0)
    expect(toFiniteNumber(null)).toBe(0)
    expect(toFiniteNumber(Number.NaN)).toBe(0)
    expect(toFiniteNumber('abc')).toBe(0)
    expect(toFiniteNumber({})).toBe(0)
  })

  it('保留有限数字（含数字字符串）', () => {
    expect(toFiniteNumber(0)).toBe(0)
    expect(toFiniteNumber(87)).toBe(87)
    expect(toFiniteNumber('12.5')).toBe(12.5)
    expect(toFiniteNumber(-3)).toBe(-3)
  })
})

describe('buildTrendPolyline', () => {
  it('空序列返回空串', () => {
    expect(buildTrendPolyline([], OPTIONS)).toBe('')
  })

  it('序列恒定（全 0）时输出合法坐标，不出现 NaN', () => {
    const points = buildTrendPolyline([0, 0, 0], OPTIONS)
    expect(points).not.toContain('NaN')
    // max === min：跨度兜底为 1，所有点贴在基线（height - padY）
    expect(points).toBe('8.0,144.0 320.0,144.0 632.0,144.0')
  })

  it('输出必须是坐标对，不含 path 命令 M/L', () => {
    const points = buildTrendPolyline([87, 5, 4], OPTIONS)
    expect(points).not.toMatch(/[ML]/)
    expect(points.split(' ')).toHaveLength(3)
  })

  it('首点取最大值贴顶、末点取最小值贴底', () => {
    const points = buildTrendPolyline([87, 5, 4], OPTIONS)
    expect(points.startsWith('8.0,16.0')).toBe(true)
    expect(points.endsWith('632.0,144.0')).toBe(true)
  })

  it('回归锁：序列含 undefined/null/NaN 时仍只输出合法数字', () => {
    // 历史缺陷：这些值参与运算得到 NaN，SVG points 被浏览器拒绝渲染
    // （`<polyline> attribute points: Expected number, "M8.0,16.0 L97.1,…"`）
    const points = buildTrendPolyline([87, undefined, null, Number.NaN, 4], OPTIONS)

    expect(points).not.toContain('NaN')
    expect(points).not.toContain('undefined')
    for (const token of numbersOf(points)) {
      expect(Number.isFinite(Number(token))).toBe(true)
    }
  })

  it('非数字字符串同样被归一（后端偶发返回字符串数字）', () => {
    const points = buildTrendPolyline(['87' as unknown as number, 'oops' as unknown as number], OPTIONS)
    expect(points).not.toContain('NaN')
    for (const token of numbersOf(points)) {
      expect(Number.isFinite(Number(token))).toBe(true)
    }
  })

  it('单点序列不除零（退化序列贴基线）', () => {
    // 单点时 max === min，跨度兜底为 1，(value - min) === 0 ⇒ 贴基线
    const points = buildTrendPolyline([5], OPTIONS)
    expect(points).toBe('8.0,144.0')
  })
})
