/**
 * PC 客户端形态（完整面板 ↔ 组件，互斥）的渲染侧桥接。
 *
 * 唯一入口：主进程 `switchAppMode`（IPC `app:switch-mode`）。
 * 渲染进程禁止自行 hide/show 窗口——Web 端没有该桥接，所有入口都据此判断是否显示。
 */
export type DesktopAppMode = 'widget' | 'full'

export type DesktopAppModeState = {
  mode: DesktopAppMode
  chosen: boolean
  tutorialDone: boolean
  /** 组件窗口是否展开（主进程唯一权威；重启后恢复上次形态） */
  expanded?: boolean
  /** 组件窗口是否置顶（右下角铆钉；默认 true，主进程唯一权威） */
  pinned?: boolean
  /** 背景填充不透明度（0=纯毛玻璃，1=完整主题底色） */
  background?: number
}

export type DesktopNavigateTarget = {
  path: string
  query?: Record<string, string>
}

export interface DesktopAppModeBridge {
  getAppMode?: () => Promise<DesktopAppModeState>
  switchAppMode?: (mode: DesktopAppMode) => Promise<DesktopAppMode>
  completeAppOnboarding?: (payload: {
    mode?: DesktopAppMode
    tutorialDone?: boolean
  }) => Promise<DesktopAppModeState>
  setWidgetExpanded?: (expanded: boolean) => Promise<boolean>
  /** 组件窗口置顶开关（右下角铆钉）；返回主进程落定后的状态。 */
  setWidgetPinned?: (pinned: boolean) => Promise<boolean>
  /** 背景填充不透明度（0=纯毛玻璃 · 1=完整底色）；返回主进程钳位后的落定值。 */
  setWidgetBackground?: (value: number) => Promise<number>
  /** 收起态状态栏悬停：临时加高窗口（0=恢复胶囊高度）。 */
  setWidgetStatusPeek?: (height: number) => Promise<number>
  openInFullPanel?: (target: DesktopNavigateTarget | string) => Promise<boolean>
  onAppModeChanged?: (callback: (payload: DesktopAppModeState) => void) => () => void
  onReplayTutorial?: (callback: () => void) => () => void
  onNavigate?: (callback: (payload: DesktopNavigateTarget) => void) => () => void
  /** 语音唤醒事件（「小钰小钰」）：payload 带命中的关键词与引擎 */
  onWake?: (callback: (payload: { keyword?: string; engine?: string }) => void) => () => void
}

export const getDesktopAppModeBridge = (): DesktopAppModeBridge | null => {
  const bridge = (window as unknown as { yujianwoDesktop?: DesktopAppModeBridge }).yujianwoDesktop
  return bridge || null
}

/** 是否具备形态切换能力（仅 Electron 桌面客户端；Web 构建永远为 false）。 */
export const isDesktopAppModeAvailable = (): boolean =>
  Boolean(getDesktopAppModeBridge()?.switchAppMode)
