/**
 * 输入草稿本地持久化（所有对话入口共用）。
 *
 * ## 为什么需要（2026-12-01 用户反馈）
 *
 * > 「在输入框中输入的消息会被刷新、关闭等动作清空，要重新输入，这是个很麻烦
 * > 的问题，需要把用户输入实时缓存到设备本地，例如我在手机上输入没发出的消息，
 * > 我刷新浏览器，或者关闭 APP 之后再打开就没了……桌面客户端和电脑 web 同理」
 *
 * 用户在手机上打了长段需求、切出去查个资料、回来就没了——必须重打。
 * 这在实际使用中是高频痛点（尤其移动端切后台被系统回收）。
 *
 * ## 设计要点
 *
 * - **按 `draftKey` 分槽**：每个对话入口独立 key（首页 / 某会话 / 我的应用 / 调试），
 *   互不覆盖。同一会话的草稿跟着会话走，切走再回来还在。
 * - **localStorage**（不是 sessionStorage）：关掉 App / 重启浏览器后仍保留。
 * - **写入节流**：输入每个字符都写会打满主线程（localStorage 同步 IO）。
 *   用 300ms 防抖 + `beforeunload` 强制落盘（防止刚打完就关页面丢最后几个字）。
 * - **发送后清空**：调用方在消息发出后调 `clear()`，避免草稿变成"幽灵输入"。
 * - **滑动过期**：默认保留 7 天（`MAX_AGE_MS`），避免历史草稿无限堆积占配额。
 * - **配额保护**：localStorage 可能写满（隐私模式/配额耗尽）——写入失败静默降级，
 *   绝不因草稿功能导致输入框不可用。
 */

const STORAGE_PREFIX = 'yujianwo-chat-draft:'
/** 草稿最长保留时间：7 天。超期视为用户已放弃。 */
export const DRAFT_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000
/** 单条草稿最大长度：防止把超大粘贴内容塞进 localStorage 挤爆配额 */
export const DRAFT_MAX_CHARS = 20000
/** 输入防抖间隔（ms） */
const WRITE_DEBOUNCE_MS = 300

export interface DraftRecord {
  text: string
  /** 最后编辑时间（epoch ms），用于过期判断 */
  updatedAt: number
  /** 该草稿属于哪个会话（可选，便于排查） */
  conversationId?: string
}

const storageKey = (draftKey: string) => `${STORAGE_PREFIX}${draftKey}`

/** 读取草稿；不存在/已过期/解析失败都返回空。 */
export function readDraft(draftKey: string): string {
  if (!draftKey || typeof window === 'undefined' || !window.localStorage) return ''
  try {
    const raw = window.localStorage.getItem(storageKey(draftKey))
    if (!raw) return ''
    const parsed = JSON.parse(raw) as DraftRecord
    const text = String(parsed?.text ?? '')
    if (!text) return ''
    const updatedAt = Number(parsed?.updatedAt ?? 0)
    if (updatedAt && Date.now() - updatedAt > DRAFT_MAX_AGE_MS) {
      // 过期草稿顺手清掉，避免占配额
      window.localStorage.removeItem(storageKey(draftKey))
      return ''
    }
    return text.slice(0, DRAFT_MAX_CHARS)
  } catch {
    return ''
  }
}

/** 写入草稿；空文本等价于清除。失败静默（配额/隐私模式）。 */
export function writeDraft(draftKey: string, text: string, conversationId?: string): void {
  if (!draftKey || typeof window === 'undefined' || !window.localStorage) return
  const normalized = String(text ?? '')
  try {
    if (!normalized.trim()) {
      window.localStorage.removeItem(storageKey(draftKey))
      return
    }
    const record: DraftRecord = {
      text: normalized.slice(0, DRAFT_MAX_CHARS),
      updatedAt: Date.now(),
      ...(conversationId ? { conversationId } : {}),
    }
    window.localStorage.setItem(storageKey(draftKey), JSON.stringify(record))
  } catch {
    // 配额满/隐私模式：草稿功能降级，不影响输入本身
  }
}

/** 清除草稿（发送成功后调用）。 */
export function clearDraft(draftKey: string): void {
  if (!draftKey || typeof window === 'undefined' || !window.localStorage) return
  try {
    window.localStorage.removeItem(storageKey(draftKey))
  } catch {
    /* 忽略 */
  }
}

/**
 * 创建一个带防抖的草稿写入器。
 *
 * 返回 `{ schedule, flush, cancel }`：
 * - `schedule(text)`：节流写入（300ms）；
 * - `flush()`：立刻落盘（发送前/页面卸载前调用）；
 * - `cancel()`：取消待写任务（发送成功后先 cancel 再 clearDraft，避免延迟写入把草稿又写回来）。
 */
export function createDraftWriter(
  draftKey: string,
  getConversationId?: () => string | undefined,
) {
  let timer: ReturnType<typeof setTimeout> | null = null
  let pending: string | null = null

  const flush = () => {
    if (timer) {
      clearTimeout(timer)
      timer = null
    }
    if (pending === null) return
    const text = pending
    pending = null
    writeDraft(draftKey, text, getConversationId?.())
  }

  const cancel = () => {
    if (timer) {
      clearTimeout(timer)
      timer = null
    }
    pending = null
  }

  const schedule = (text: string) => {
    pending = text
    if (timer) return
    timer = setTimeout(() => {
      timer = null
      flush()
    }, WRITE_DEBOUNCE_MS)
  }

  return { schedule, flush, cancel }
}
