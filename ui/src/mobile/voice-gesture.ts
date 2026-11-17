/** 语音手势判定（纯函数，单一权威）：按住说话时的滑动方向 → 松手后的动作。 */
export type VoiceGesture = 'none' | 'cancel' | 'lock' | 'live'

/**
 * 横向触发阈值（像素）：低于该位移视为抖动，松手仍按「发送」处理。
 * 2026-11-17 从 60 提到 90：60px 在手机上太容易误触（按住时手指轻微偏移就进锁定/实时）。
 */
export const VOICE_GESTURE_THRESHOLD = 90
/** 上滑取消阈值：比横向略小，避免想取消却滑不到。 */
export const VOICE_CANCEL_THRESHOLD = 80

/**
 * 根据按下后的累计位移判定手势（**只在松手时执行**；拖动过程仅用于轨道可视化）：
 * - 上滑（纵向占优且超过取消阈值）→ `cancel`；
 * - 右滑（横向占优且超过横向阈值）→ `lock`（锁定持续收听）；
 * - 左滑 → `live`（进入实时对话）；
 * - 否则 `none`（正常发送）。
 */
export function resolveVoiceGesture(dx: number, dy: number): VoiceGesture {
  const absX = Math.abs(dx)
  const absY = Math.abs(dy)
  if (dy < -VOICE_CANCEL_THRESHOLD && absY >= absX) return 'cancel'
  if (absX < VOICE_GESTURE_THRESHOLD || absX < absY) return 'none'
  return dx > 0 ? 'lock' : 'live'
}
