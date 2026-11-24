/**
 * 小钰符号（玉环）的状态与描边（纯函数，便于单测与复用）。
 *
 * 设计取向（2026-11-25）：不抄 ZCode 的九色瓦片脸，用小钰人设自身的意象——
 * 「钰」= 玉。玉环（璧）在中国语境里代表完整、贯通、守约：
 * - 环完整 + 中心一点 = 已成事（success）；
 * - 环上一段弧在转 = 正在运转（running）；
 * - 虚线环 + 呼吸点 = 未开工 / 等人（pending）；
 * - 环有缺口 = 中途失败（error）；
 * - 细灰环 = 已取消（cancelled）。
 *
 * 只用单一描边色（跟随父级 currentColor / 主题 accent），不做彩色堆叠：
 * 卡片密度已经很高，符号负责「一眼看出在不在干活」，不负责喧哗。
 */

export type XiaoyuMarkStatus = 'pending' | 'running' | 'success' | 'error' | 'cancelled'

const STATUS_ALIASES: Record<string, XiaoyuMarkStatus> = {
  pending: 'pending',
  queued: 'pending',
  accepted: 'pending',
  needs_attention: 'pending',
  waiting_person: 'pending',
  running: 'running',
  idle: 'running',
  suspendable: 'running',
  success: 'success',
  completed: 'success',
  error: 'error',
  failed: 'error',
  cancelled: 'cancelled',
  interrupted: 'cancelled',
  lost: 'cancelled',
}

export const normalizeXiaoyuMarkStatus = (raw?: string): XiaoyuMarkStatus =>
  STATUS_ALIASES[String(raw || '').trim().toLowerCase()] || 'pending'

/** 外环描边：整数时是实线完整的玉环，其余用缺口/虚线表达状态。 */
export const xiaoyuRingDash = (status: XiaoyuMarkStatus): string => {
  switch (status) {
    case 'pending':
      return '2 3'
    case 'running':
      return '38 16'
    case 'error':
      return '13 4 13 4'
    case 'cancelled':
      return '6 4'
    case 'success':
    default:
      return '0'
  }
}

/** 是否需要中心点（成事一点 / 待人呼吸点）。 */
export const xiaoyuShowsCore = (status: XiaoyuMarkStatus): boolean =>
  status === 'success' || status === 'pending'
