/**
 * 会话名称展示归一。
 *
 * 后端创建会话时写入的默认名是英文哨兵值 `New Conversation`；直接展示会让中文
 * 用户看到一串英文（移动端会话列表、桌面侧栏尤为明显）。这里把「空值 / 默认名」
 * 统一映射为当前语言的「新对话」，真实标题原样返回。
 */

export const DEFAULT_CONVERSATION_NAME = 'New Conversation'

export const displayConversationName = (
  name: string | null | undefined,
  t: (key: string) => string,
): string => {
  const value = String(name || '').trim()
  if (!value || value === DEFAULT_CONVERSATION_NAME) return t('chat.untitledConversation')
  return value
}
