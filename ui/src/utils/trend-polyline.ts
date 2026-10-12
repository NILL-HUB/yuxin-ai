/**
 * 折线图坐标构造（管理端仪表盘趋势图）。
 *
 * 为什么单独成模块：这是纯函数，且历史缺陷正出在这里——
 * 序列里任何一个非数字（`undefined` / `null` / `NaN` / 非数字字符串）参与运算
 * 都会得到 `NaN`，拼进 SVG `points` 后浏览器报
 * `<polyline> attribute points: Expected number, "M8.0,16.0 L97.1,…"`，
 * 整条曲线静默不渲染（实测管理端后台首页控制台反复报此错）。
 * 抽出来才能用单测锁住"输出永远是合法数字"这一不变量。
 */

/** 归一为有限数字：`undefined` / `null` / 非数字字符串 / `NaN` 一律归 0。 */
export const toFiniteNumber = (value: unknown): number => {
  const numeric = Number(value)
  return Number.isFinite(numeric) ? numeric : 0
}

export type TrendPolylineOptions = {
  width: number
  height: number
  padX: number
  padY: number
}

/**
 * 把数值序列转成 SVG `polyline` 的 `points` 字符串。
 *
 * - 空序列返回空串（调用方据此不渲染曲线）；
 * - 所有取值先经 `toFiniteNumber` 归一，保证输出只含合法数字；
 * - 序列恒定时（max === min）用 1 作跨度，避免除零。
 */
export const buildTrendPolyline = (
  values: Array<number | null | undefined>,
  { width, height, padX, padY }: TrendPolylineOptions,
): string => {
  if (!values.length) return ''
  const series = values.map(toFiniteNumber)
  const max = Math.max(...series)
  const min = Math.min(...series)
  const span = max - min || 1
  const stepX = (width - padX * 2) / Math.max(series.length - 1, 1)
  return series
    .map((value, index) => {
      const x = padX + index * stepX
      const y = height - padY - ((value - min) / span) * (height - padY * 2)
      return `${index === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')
}
