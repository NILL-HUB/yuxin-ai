/**
 * 会话名称展示归一（所有端唯一入口）。
 *
 * 后端创建会话时写入的默认名是英文哨兵值 `New Conversation`；历史模型失败
 * 路径还写入过中文哨兵 `新的会话`。直接展示会让用户看到英文/无意义标题
 * （移动端会话列表、桌面侧栏、组件状态栏尤为明显）。
 *
 * 命名链路已改为「首条用户消息结构化标题 → LLM 语义标题」，正常会话不再
 * 出现哨兵；这里的归一负责：空值/哨兵 → 当前语言的「新对话」，有首条
 * 用户消息摘要时优先用它（比纯兜底更可指代）。
 */

export const DEFAULT_CONVERSATION_NAME = 'New Conversation'
export const LEGACY_DEFAULT_CONVERSATION_NAME = '新的会话'

const CONVERSATION_NAME_SENTINELS = new Set([
  DEFAULT_CONVERSATION_NAME,
  LEGACY_DEFAULT_CONVERSATION_NAME,
])

/** 名称是否为空/哨兵（需要兜底展示）。 */
export const isConversationNameSentinel = (name?: string | null): boolean => {
  const value = String(name || '').trim()
  return !value || CONVERSATION_NAME_SENTINELS.has(value)
}

export const displayConversationName = (
  name: string | null | undefined,
  t: (key: string) => string,
): string => {
  if (isConversationNameSentinel(name)) return t('chat.untitledConversation')
  return String(name || '').trim()
}

type SessionNameSource = {
  name?: string | null
  human_message?: string | null
}

/**
 * 列表/状态栏的会话名：真实标题 > 首条用户消息摘要 > 「新对话」。
 * 三端（移动端两个列表 + 桌面组件）此前各写一份同样的判断，统一到这里。
 */
export const resolveSessionDisplayName = (
  item: SessionNameSource | null | undefined,
  t: (key: string) => string,
  limit = 40,
): string => {
  const raw = String(item?.name || '').trim()
  if (!isConversationNameSentinel(raw)) return raw
  const preview = String(item?.human_message || '')
    .replace(/\s+/g, ' ')
    .trim()
  if (!preview) return t('chat.untitledConversation')
  return preview.length > limit ? `${preview.slice(0, limit)}…` : preview
}
