/** 语音手势判定（纯函数，单一权威）：按住说话时的滑动方向 → 下一步动作。 */
export type VoiceGesture = 'none' | 'cancel' | 'lock' | 'live'

/** 触发阈值（像素）：小于该位移视为抖动。 */
export const VOICE_GESTURE_THRESHOLD = 60
/** 上滑取消阈值（比横向略大，避免误取消）。 */
export const VOICE_CANCEL_THRESHOLD = 70

/**
 * 根据按下后的位移判定手势：
 * - 上滑（纵向占优且超过阈值）→ `cancel`（取消发送）；
 * - 右滑（横向占优且超过阈值）→ `lock`（锁定持续收听）；
 * - 左滑 → `live`（进入实时对话）；
 * - 否则 `none`（继续按住录音）。
 */
export function resolveVoiceGesture(dx: number, dy: number): VoiceGesture {
  const absX = Math.abs(dx)
  const absY = Math.abs(dy)
  if (dy < -VOICE_CANCEL_THRESHOLD && absY >= absX) return 'cancel'
  if (absX < VOICE_GESTURE_THRESHOLD || absX < absY) return 'none'
  return dx > 0 ? 'lock' : 'live'
}
