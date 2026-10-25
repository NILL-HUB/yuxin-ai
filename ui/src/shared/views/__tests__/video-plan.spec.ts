/**
 * 计划时间几何单测（工作台面板与预览播放器共用——单一权威）。
 *
 * 重点：变速曲线数学与**后端** `_curve_segment_integral` 跨端一致——
 * 用同一个已知输入（子弹时间曲线、源 2.0s）锁定输出 2.464s（该数值由
 * 后端真实 ffmpeg 渲染实测验证，见 api/test/.../test_ffmpeg_finish.py
 * ::test_real_ffmpeg_curve_duration_matches_integral）。两处漂移会让
 * "预览时长 ≠ 成片时长"，此单测是拦栏。
 */
import { describe, expect, it } from 'vitest'
import {
  clipDuration,
  clipSourceSpan,
  curveOutputTime,
  curveSourceTime,
  curveSpeedAt,
  locateAt,
  sourceTimeAt,
  type CurvePoint,
} from '../video-plan'

// 与后端测试同一曲线：0.0–0.4s 常速 → 0.4–0.6s 减速到 0.5x → 0.6–1.0s 回升
const BULLET: CurvePoint[] = [
  { pos: 0.0, speed: 1.0 },
  { pos: 0.4, speed: 1.0 },
  { pos: 0.6, speed: 0.5 },
  { pos: 1.0, speed: 1.0 },
]

describe('video-plan curve math', () => {
  it('constant curve matches analytic t/s', () => {
    const flat: CurvePoint[] = [
      { pos: 0, speed: 2 },
      { pos: 1, speed: 2 },
    ]
    expect(curveOutputTime(flat, 10, 4)).toBeCloseTo(2.0, 6)
  })

  it('bullet-time curve output matches backend-measured 2.464s (跨端锁定)', () => {
    // 后端真实 ffmpeg 渲染实测 2.464s（误差 ±0.25 内）；此处按同一数学断言
    expect(curveOutputTime(BULLET, 2.0, 2.0)).toBeCloseTo(2.464, 2)
  })

  it('source time is the inverse of output time (round-trip)', () => {
    for (const outSec of [0.2, 0.9, 1.4, 2.1]) {
      const srcSec = curveSourceTime(BULLET, 2.0, outSec)
      expect(curveOutputTime(BULLET, 2.0, srcSec)).toBeCloseTo(outSec, 2)
    }
  })

  it('clip duration uses curve total when present', () => {
    const clip = {
      document_id: 'd',
      in_sec: 0,
      out_sec: 2.0,
      speed: 1.0,
      speed_curve: BULLET,
    }
    expect(clipSourceSpan(clip)).toBeCloseTo(2.0, 6)
    expect(clipDuration(clip)).toBeCloseTo(2.464, 2)
    // 无曲线走 (out-in)/speed
    expect(clipDuration({ document_id: 'd', in_sec: 0, out_sec: 2, speed: 2 })).toBeCloseTo(1.0, 6)
  })

  it('sourceTimeAt maps timeline seconds through the curve', () => {
    const clip = { document_id: 'd', in_sec: 1.0, out_sec: 3.0, speed: 1.0, speed_curve: BULLET }
    // 成片 0s → 素材起点 1.0s；成片末尾（2.464s）→ 素材终点 3.0s
    expect(sourceTimeAt(clip, 0)).toBeCloseTo(1.0, 2)
    expect(sourceTimeAt(clip, clipDuration(clip))).toBeCloseTo(3.0, 1)
  })

  it('instant speed interpolates linearly across segments', () => {
    // pos→素材时间 = pos×2.0：断点 0 / 0.8 / 1.2 / 2.0s
    // 段 0.8–1.2s 速度 1.0→0.5 线性：中点 1.0s = 0.75
    expect(curveSpeedAt(BULLET, 2.0, 1.0)).toBeCloseTo(0.75, 2)
    expect(curveSpeedAt(BULLET, 2.0, 0.1)).toBeCloseTo(1.0, 4)
    expect(curveSpeedAt(BULLET, 2.0, 1.4)).toBeCloseTo(0.625, 2)
  })

  it('locateAt stays consistent with curved clip durations', () => {
    const clips = [
      { document_id: 'a', in_sec: 0, out_sec: 2, speed_curve: BULLET },
      { document_id: 'b', in_sec: 0, out_sec: 2, speed: 1 },
    ]
    const offsets = [0, clipDuration(clips[0])]
    expect(locateAt(clips, offsets, 1.0).index).toBe(0)
    expect(locateAt(clips, offsets, 2.6).index).toBe(1)
    expect(locateAt(clips, offsets, 4.6).index).toBe(-1)
  })
})
