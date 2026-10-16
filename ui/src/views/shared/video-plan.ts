/**
 * 出片计划（plan）的时间几何：片段时长 / 偏移 / 时刻定位（**单一权威**）。
 *
 * 工作台面板（时间轴几何）与预览播放器（rAF 主时钟定位）共用本模块——
 * 两处各写一份的时间换算会漂移（历史教训：白名单式重复实现丢字段/差一帧）。
 */

export interface PlanClip {
  document_id?: string
  knowledge_base_id?: string
  in_sec?: number | string | null
  out_sec?: number | string | null
  speed?: number | string | null
  grade?: string
  [key: string]: unknown
}

/** 片段在成片时间轴上的时长（秒）：(out - in) / speed，最小 0.2s（与 normalize 口径一致）。 */
export const clipDuration = (clip: PlanClip): number => {
  const start = Number(clip.in_sec || 0)
  const out = clip.out_sec == null ? start + 8 : Number(clip.out_sec)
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

/** 时间轴时刻 → 素材时刻（秒）：in_sec + 片段内相对位置 × speed。 */
export const sourceTimeAt = (clip: PlanClip, within: number): number =>
  Number(clip.in_sec || 0) + Math.max(0, within) * (Number(clip.speed || 1) || 1)
