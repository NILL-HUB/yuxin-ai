/**
 * 用户端左侧栏宽度（展开态）的单一事实源。
 *
 * - 收起态固定为 `SIDEBAR_COLLAPSED_WIDTH`，不参与拖动；
 * - 展开态宽度由拖动 / 键盘调整后持久化到 localStorage，刷新后恢复；
 * - 读取时统一 clamp，避免历史脏值（0、NaN、超大值）把布局撑坏。
 */

export const SIDEBAR_COLLAPSED_WIDTH = 80
export const SIDEBAR_DEFAULT_WIDTH = 272
export const SIDEBAR_MIN_WIDTH = 216
export const SIDEBAR_MAX_WIDTH = 420
export const SIDEBAR_WIDTH_STORAGE_KEY = 'yujianwo-sidebar-width'

export const clampSidebarWidth = (value: number): number => {
  if (!Number.isFinite(value)) return SIDEBAR_DEFAULT_WIDTH
  return Math.min(Math.max(Math.round(value), SIDEBAR_MIN_WIDTH), SIDEBAR_MAX_WIDTH)
}

export const readStoredSidebarWidth = (storage?: Storage | null): number => {
  if (!storage) return SIDEBAR_DEFAULT_WIDTH
  try {
    const raw = Number(storage.getItem(SIDEBAR_WIDTH_STORAGE_KEY))
    return Number.isFinite(raw) && raw > 0 ? clampSidebarWidth(raw) : SIDEBAR_DEFAULT_WIDTH
  } catch {
    // localStorage 不可用（隐私模式 / 安全沙箱）时退回默认宽度
    return SIDEBAR_DEFAULT_WIDTH
  }
}

export const persistSidebarWidth = (width: number, storage?: Storage | null): void => {
  if (!storage) return
  try {
    storage.setItem(SIDEBAR_WIDTH_STORAGE_KEY, String(clampSidebarWidth(width)))
  } catch {
    // 写入失败只影响「下次打开」的恢复，本次会话内宽度仍然生效
  }
}
