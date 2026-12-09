const fs = require('node:fs')
const path = require('node:path')

/**
 * PC 客户端两种形态：完整面板（full）与组件（widget）。
 *
 * 互斥显示由 main.js 的 switchAppMode 唯一实现；本模块只负责**纯数据**：
 * 模式合法性、组件默认位置、越界回落与持久化（可单测，不依赖 Electron）。
 */
const MODES = ['widget', 'full']
const DEFAULT_MODE = 'widget'
/** 组件窗口默认置顶：缺省（未写过该字段）视为置顶。 */
const DEFAULT_WIDGET_PINNED = true

/** 组件窗口尺寸：收起为胶囊条，展开为面板（可拉宽拉高，界限如下）。 */
const WIDGET = {
  width: 560,
  collapsedWidth: 470,
  minWidth: 470,
  maxWidth: 900,
  collapsedHeight: 54,
  expandedHeight: 780,
  minHeight: 540,
  maxHeight: 920,
}

/** 收起态状态栏悬停展开的最大额外高度（任务列表 peek）。 */
const WIDGET_STATUS_PEEK_MAX = 280

/** 悬停展开高度：非法/负值按 0（收起），上限 WIDGET_STATUS_PEEK_MAX。 */
function sanitizeStatusPeek(raw) {
  const value = Number(raw)
  if (!Number.isFinite(value) || value <= 0) return 0
  return Math.min(WIDGET_STATUS_PEEK_MAX, Math.round(value))
}

/** 展开尺寸的合法范围（用户拉宽/拉高后记忆）。 */
function sanitizeWidgetSize(raw) {
  const width = raw && Number.isFinite(raw.width) ? Math.round(raw.width) : WIDGET.width
  const height = raw && Number.isFinite(raw.height) ? Math.round(raw.height) : WIDGET.expandedHeight
  return {
    width: Math.min(WIDGET.maxWidth, Math.max(WIDGET.minWidth, width)),
    height: Math.min(WIDGET.maxHeight, Math.max(WIDGET.minHeight, height)),
  }
}

/** 至少保留这么多像素可见，避免显示器拔出后组件拖不回来。 */
const MIN_VISIBLE = 48

/**
 * 组件背景填充不透明度合法范围（0–1）。
 *
 * 语义（2026-12-03 用户澄清后修正）：调的是**背景填充的浓淡**，不是整体透明度。
 *   1 = 完整主题底色；0 = 背景填充完全消失，只剩毛玻璃模糊 + 边框 + 内高光，
 *   文字/图标始终清晰可读（相当于一块纯玻璃）。
 *
 * 为什么下限是 0（不再是 0.15）：这里不需要"防止看不见"——文字与边框不参与淡化，
 * 拉到 0 仍是可辨认的玻璃面板；而用户明确要「拉到 0 变成纯毛玻璃」。
 */
const WIDGET_BACKGROUND_MIN = 0
const WIDGET_BACKGROUND_MAX = 1

/** 默认唤醒词：产品口径「小钰小钰」，与手机语音助手一致。 */
const DEFAULT_WAKE_KEYWORD = '小钰小钰'

/** 唤醒词合法性：非空、去首尾空白、限 20 字符（避免误触与超长串）。 */
function sanitizeWakeKeyword(raw) {
  const value = String(raw ?? '').trim()
  if (!value) return DEFAULT_WAKE_KEYWORD
  return value.slice(0, 20)
}

function sanitizeWidgetBackground(raw) {
  if (!linear(raw)) return WIDGET_BACKGROUND_MAX
  return Math.min(
    WIDGET_BACKGROUND_MAX,
    Math.max(WIDGET_BACKGROUND_MIN, Math.round(raw * 100) / 100),
  )
}

const linear = (value) => typeof value === 'number' && Number.isFinite(value)

function normalizeMode(value, fallback = DEFAULT_MODE) {
  return MODES.includes(value) ? value : fallback
}

/** 默认位置：主屏工作区顶部居中。 */
function defaultWidgetPosition(display) {
  const area = (display && display.workArea) || { x: 0, y: 0, width: 1920, height: 1080 }
  return {
    x: Math.round(area.x + (area.width - WIDGET.width) / 2),
    y: Math.round(area.y + 12),
  }
}

/**
 * 位置合法性：至少在某个屏幕上有 MIN_VISIBLE 可见；否则回落到主屏顶部居中。
 * 注意只校验左上角坐标与最小可见面积——宽度固定 470，展开高度由主进程控制。
 */
function sanitizeWidgetPosition(raw, displays) {
  const list = Array.isArray(displays) ? displays : []
  const primary = list.find((display) => display && display.workArea) || null
  const fallback = defaultWidgetPosition(primary)
  if (!raw || !linear(raw.x) || !linear(raw.y)) return fallback
  const visible = list.some(({ workArea: area } = {}) => {
    if (!area) return false
    const overlapX =
      Math.min(raw.x + WIDGET.collapsedWidth, area.x + area.width) - Math.max(raw.x, area.x)
    const overlapY =
      Math.min(raw.y + WIDGET.collapsedHeight, area.y + area.height) - Math.max(raw.y, area.y)
    return overlapX >= MIN_VISIBLE && overlapY >= MIN_VISIBLE
  })
  return visible ? { x: Math.round(raw.x), y: Math.round(raw.y) } : fallback
}

/** 读取模式配置；文件缺失/损坏一律按默认（widget、未选择）处理。 */
function loadAppMode(filePath) {
  let raw = null
  try {
    raw = JSON.parse(fs.readFileSync(filePath, 'utf-8'))
  } catch {
    raw = null
  }
  const state = raw && typeof raw === 'object' ? raw : {}
  const position = state.widgetPosition
  return {
    mode: normalizeMode(state.mode),
    chosen: state.chosen === true,
    tutorialDone: state.tutorialDone === true,
    // 只有显式关闭才算取消置顶：老配置没有该字段时保持默认置顶。
    widgetPinned: state.widgetPinned !== false,
    widgetPosition:
      position && linear(position.x) && linear(position.y)
        ? { x: Math.round(position.x), y: Math.round(position.y) }
        : null,
    widgetSize: sanitizeWidgetSize(state.widgetSize),
    // 组件展开态（2026-12-03）：窗口被销毁重建（应用重启 / 渲染进程崩溃）后
    // 回到用户上次的形态，而不是固定收起成胶囊——用户重开时输入框直接可见。
    widgetExpanded: state.widgetExpanded === true,
    // 组件背景填充不透明度（0=纯玻璃 · 1=完整主题底色），「我的→外观」滑条调节
    widgetBackground: sanitizeWidgetBackground(state.widgetBackground),
    // 语音唤醒（2026-12-10）：默认关闭，开启后常驻监听；默认词「小钰小钰」。
    // 声纹识别未实现——默认任何人对麦克风说唤醒词都会触发（与手机助手默认一致）。
    wakeEnabled: state.wakeEnabled === true,
    wakeKeyword: sanitizeWakeKeyword(state.wakeKeyword),
  }
}

function saveAppMode(filePath, state) {
  try {
    fs.mkdirSync(path.dirname(filePath), { recursive: true })
    fs.writeFileSync(filePath, JSON.stringify(state, null, 2), 'utf-8')
    return true
  } catch {
    return false
  }
}

module.exports = {
  DEFAULT_WAKE_KEYWORD,
  sanitizeWakeKeyword,
  WIDGET_STATUS_PEEK_MAX,
  sanitizeStatusPeek,
  DEFAULT_MODE,
  DEFAULT_WIDGET_PINNED,
  MIN_VISIBLE,
  MODES,
  WIDGET,
  defaultWidgetPosition,
  loadAppMode,
  normalizeMode,
  sanitizeWidgetBackground,
  sanitizeWidgetPosition,
  sanitizeWidgetSize,
  saveAppMode,
}
