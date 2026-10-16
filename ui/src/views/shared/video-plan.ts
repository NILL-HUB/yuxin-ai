/**
 * 出片计划（plan）的时间几何：片段时长 / 偏移 / 时刻定位（**单一权威**）。
 *
 * 工作台面板（时间轴几何）与预览播放器（rAF 主时钟定位）共用本模块——
 * 两处各写一份的时间换算会漂移（历史教训：白名单式重复实现丢字段/差一帧）。
 */

export interface CurvePoint {
  pos: number
  speed: number
}

export interface PlanClip {
  document_id?: string
  knowledge_base_id?: string
  in_sec?: number | string | null
  out_sec?: number | string | null
  speed?: number | string | null
  /** 变速曲线（分段线性速度；与后端 normalize_speed_curve 同 schema） */
  speed_curve?: CurvePoint[] | null
  /** 光流补帧（成片渲染时生效；预览不解码插帧） */
  interpolate?: string
  grade?: string
  [key: string]: unknown
}

// ── 变速曲线数学（与后端 _curve_segment_integral 同一公式——两处漂移会
// "预览时长 ≠ 成片时长"，故公式在这里复刻并以单测锁定）──────────────
const segmentIntegral = (
  points: CurvePoint[],
  idx: number,
  duration: number,
  localSec?: number,
): number => {
  const segStart = points[idx].pos * duration
  const segEnd = points[idx + 1].pos * duration
  const span = Math.max(0, segEnd - segStart)
  const local = localSec == null ? span : Math.max(0, Math.min(localSec, span))
  const s0 = points[idx].speed
  const s1 = points[idx + 1].speed
  const k = (s1 - s0) / Math.max(1e-9, span)
  if (Math.abs(k) < 1e-9) return local / s0
  return Math.log((s0 + k * local) / s0) / k
}

/** 输出时间 F(t)（秒）：∫0^t du/s(u)。 */
export const curveOutputTime = (points: CurvePoint[], duration: number, atSec: number): number => {
  if (!(duration > 0) || points.length < 2) return Math.max(0, atSec)
  const t = Math.max(0, Math.min(atSec, duration))
  let acc = 0
  for (let idx = 0; idx < points.length - 1; idx += 1) {
    const segStart = points[idx].pos * duration
    if (t <= segStart) break
    acc += segmentIntegral(points, idx, duration, t - segStart)
    if (t <= points[idx + 1].pos * duration) break
  }
  return acc
}

/** 曲线下片段总输出时长（= 成片时间轴上的时长）。 */
export const curveTotalDuration = (points: CurvePoint[], duration: number): number =>
  curveOutputTime(points, duration, duration)

/** 反演：输出时间 F → 素材时间 t（F 单调递增，二分 24 次足够精确）。 */
export const curveSourceTime = (points: CurvePoint[], duration: number, outSec: number): number => {
  if (!(duration > 0) || points.length < 2) return 0
  let lo = 0
  let hi = duration
  for (let i = 0; i < 24; i += 1) {
    const mid = (lo + hi) / 2
    if (curveOutputTime(points, duration, mid) < outSec) lo = mid
    else hi = mid
  }
  return (lo + hi) / 2
}

/** 素材时刻 t 的瞬时速度（分段线性插值）——预览 playbackRate 用。 */
export const curveSpeedAt = (points: CurvePoint[], duration: number, atSec: number): number => {
  if (points.length < 2) return 1
  const t = Math.max(0, Math.min(atSec, duration))
  for (let idx = 0; idx < points.length - 1; idx += 1) {
    const segStart = points[idx].pos * duration
    const segEnd = points[idx + 1].pos * duration
    if (t <= segEnd || idx === points.length - 2) {
      const span = Math.max(1e-9, segEnd - segStart)
      const ratio = Math.max(0, Math.min(1, (t - segStart) / span))
      return points[idx].speed + (points[idx + 1].speed - points[idx].speed) * ratio
    }
  }
  return points[points.length - 1].speed
}

/** 片段在成片时间轴上的时长（秒）：曲线优先；否则 (out - in) / speed，最小 0.2s。 */
export const clipDuration = (clip: PlanClip): number => {
  const start = Number(clip.in_sec || 0)
  const out = clip.out_sec == null ? start + 8 : Number(clip.out_sec)
  const curve = clip.speed_curve
  if (curve && curve.length >= 2 && out - start > 0) {
    return Math.max(0.2, curveTotalDuration(curve, out - start))
  }
  const speed = Number(clip.speed || 1) || 1
  return Math.max(0.2, (out - start) / speed)
}

/** 各片段的起始偏移（成片时间轴，秒）。 */
export const clipOffsets = (clips: PlanClip[]): number[] => {
  let acc = 0
  return clips.map((clip) => {
    const offset = acc
    acc += clipDuration(clip)
    return offset
  })
}

export const totalDuration = (clips: PlanClip[]): number =>
  clips.reduce((sum, clip) => sum + clipDuration(clip), 0)

/** 时刻定位：返回所在片段 index 与片段内相对位置（秒）；越界返回 index=-1。 */
export const locateAt = (
  clips: PlanClip[],
  offsets: number[],
  seconds: number,
): { index: number; within: number } => {
  for (let i = 0; i < clips.length; i += 1) {
    const offset = offsets[i] ?? 0
    if (seconds >= offset && seconds < offset + clipDuration(clips[i])) {
      return { index: i, within: seconds - offset }
    }
  }
  return { index: -1, within: 0 }
}

/** 片段的素材区间时长（秒）。 */
export const clipSourceSpan = (clip: PlanClip): number => {
  const start = Number(clip.in_sec || 0)
  const out = clip.out_sec == null ? start + 8 : Number(clip.out_sec)
  return Math.max(0, out - start)
}

/** 时间轴时刻 → 素材时刻（秒）：曲线反演；否则 in_sec + 相对位置 × speed。 */
export const sourceTimeAt = (clip: PlanClip, within: number): number => {
  const start = Number(clip.in_sec || 0)
  const curve = clip.speed_curve
  if (curve && curve.length >= 2) {
    return start + curveSourceTime(curve, clipSourceSpan(clip), Math.max(0, within))
  }
  return start + Math.max(0, within) * (Number(clip.speed || 1) || 1)
}
