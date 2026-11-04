/**
 * 折线图坐标构造（管理端仪表盘趋势图）。
 *
 * 这个纯函数踩过两次坑，单测分别锁住：
 * 1. 序列里任何非数字（`undefined` / `null` / `NaN` / 非数字字符串）参与运算都会
 *    得到 `NaN`，浏览器拒绝渲染整条曲线；
 * 2. **格式必须是 `x,y x,y` 坐标对**——`M` / `L` 是 `<path d>` 的命令，写进
 *    `<polyline points>` 会被浏览器判为非法（控制台报
 *    `<polyline> attribute points: Expected number, "M8.0,144.0 L97.1…"`），
 *    曲线同样静默不渲染。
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
 * - 序列恒定时（max === min）用 1 作跨度，避免除零；
 * - 输出形如 `8.0,144.0 97.1,38.0`（坐标对，不带路径命令）。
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
      return `${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')
}
