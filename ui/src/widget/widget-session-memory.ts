/**
 * 组件窗口「上次打开的那个会话」记忆（2026-12-03 用户反馈）。
 *
 * ## 为什么需要
 *
 * 用户在组件里打开某个会话正在看进度，从托盘收起/展开、或窗口被系统关闭后
 * 重新打开，组件回到「空白对话」——正在看的会话丢了，得再去会话列表里翻。
 *
 * 主进程已把组件窗口的 `close` 拦成 `hide`（窗口保活、内存态不丢，见
 * `desktop/main.js` 的 widgetWindow.on('close')），但**应用重启**、
 * **渲染进程崩溃重载**、**从完整面板切回组件**这几种场景仍会重新初始化，
 * 所以还需要一层落盘记忆作为兜底。
 *
 * ## 设计
 *
 * - 只记「会话 id」这一个事实，不缓存消息内容（消息永远以后端为准）。
 * - localStorage（跨重启保留），键名带 `v1` 便于将来改结构时丢弃旧值。
 * - 读写全部 try/catch 兜底：隐私模式/配额满时静默降级为「不记忆」，
 *   绝不因为记忆功能让组件打不开。
 * - **恢复时机必须晚于会话列表加载**：直接用 id 调 openConversation 即可，
 *   不需要先确认它还在列表里（后端会校验归属，失效则前端回落到空对话）。
 */

const STORAGE_KEY = 'yujianwo-widget:last-conversation:v1'

/** 读取上次打开的会话 id；无记忆/读取失败返回空串。 */
export function readLastWidgetConversation(): string {
  if (typeof window === 'undefined' || !window.localStorage) return ''
  try {
    return String(window.localStorage.getItem(STORAGE_KEY) || '').trim()
  } catch {
    return ''
  }
}

/** 记住当前会话（传空串等价于清除：如用户主动新建会话时）。 */
export function rememberWidgetConversation(conversationId: string): void {
  if (typeof window === 'undefined' || !window.localStorage) return
  const normalized = String(conversationId || '').trim()
  try {
    if (!normalized) {
      window.localStorage.removeItem(STORAGE_KEY)
      return
    }
    window.localStorage.setItem(STORAGE_KEY, normalized)
  } catch {
    /* 配额满/隐私模式：记忆功能降级，不影响使用 */
  }
}
