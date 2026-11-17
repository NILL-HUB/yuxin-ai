/** 语音手势判定（纯函数，单一权威）：按住说话时的滑动方向 → 松手后的动作。 */
export type VoiceGesture = 'none' | 'cancel' | 'lock' | 'live'

/**
 * 横向触发阈值（像素）：低于该位移视为抖动，松手仍按「发送」处理。
 * 2026-11-17 从 60 提到 90：60px 在手机上太容易误触（按住时手指轻微偏移就进锁定/实时）。
 */
export const VOICE_GESTURE_THRESHOLD = 90

/**
 * 根据按下后的累计位移判定手势（**只在松手时执行**；拖动过程仅用于落点高亮）：
 * - 指针中心进入「取消胶囊」热区（`overCancel`，由调用方按 DOM 矩形命中判定）→ `cancel`；
 *   取消**不再按纵向位移阈值判定**——必须真的滑到胶囊上才取消，避免上滑误触。
 * - 右滑（横向占优且超过横向阈值）→ `lock`（锁定持续收听）；
 * - 左滑 → `live`（进入实时对话）；
 * - 否则 `none`（正常发送）。
 */
export function resolveVoiceGesture(dx: number, dy: number, overCancel = false): VoiceGesture {
  if (overCancel) return 'cancel'
  const absX = Math.abs(dx)
  const absY = Math.abs(dy)
  if (absX < VOICE_GESTURE_THRESHOLD || absX < absY) return 'none'
  return dx > 0 ? 'lock' : 'live'
}
