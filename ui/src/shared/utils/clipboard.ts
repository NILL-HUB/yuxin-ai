/**
 * 复制文本到剪贴板（单一入口）。
 *
 * 顺序（2026-11-22 实测教训）：桌面端组件窗口用 file:// 加载，**不是安全上下文**，
 * `navigator.clipboard` 会被拒绝（点了复制按钮没有任何反应），且 `execCommand`
 * 在部分环境也会静默失败。因此优先走 Electron 主进程暴露的剪贴板通道，
 * 再回退浏览器 API，最后回退 execCommand，并返回是否成功供 UI 提示。
 */
export const copyTextToClipboard = async (text: string): Promise<boolean> => {
  const value = String(text ?? '')
  const desktopBridge = (
    globalThis as { yujianwoClipboard?: { writeText?: (t: string) => Promise<boolean> } }
  ).yujianwoClipboard
  if (desktopBridge?.writeText) {
    try {
      await desktopBridge.writeText(value)
      return true
    } catch {
      // 继续走下面的兜底
    }
  }

  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(value)
      return true
    } catch {
      // 非安全上下文 / 权限被拒：继续兜底
    }
  }

  if (typeof document === 'undefined') return false

  try {
    const textarea = document.createElement('textarea')
    textarea.value = value
    textarea.style.position = 'fixed'
    textarea.style.left = '-9999px'
    textarea.style.top = '-9999px'
    document.body.appendChild(textarea)
    textarea.focus()
    textarea.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(textarea)
    return ok
  } catch {
    return false
  }
}
