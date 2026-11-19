import { describe, expect, it } from 'vitest'
import {
  DEFAULT_CONVERSATION_NAME,
  displayConversationName,
  isConversationNameSentinel,
  resolveSessionDisplayName,
} from '@/shared/utils/conversation-display'

const t = (key: string) => key

describe('displayConversationName', () => {
  it('把后端默认英文名映射为当前语言的「新对话」', () => {
    expect(displayConversationName(DEFAULT_CONVERSATION_NAME, t)).toBe('chat.untitledConversation')
  })

  it('空名称同样落默认文案', () => {
    expect(displayConversationName('', t)).toBe('chat.untitledConversation')
    expect(displayConversationName(null, t)).toBe('chat.untitledConversation')
    expect(displayConversationName('   ', t)).toBe('chat.untitledConversation')
  })

  it('真实标题原样展示', () => {
    expect(displayConversationName('整理本周周报', t)).toBe('整理本周周报')
  })
})

describe('conversation sentinels', () => {
  it('中文模型失败哨兵也归一到「新对话」', () => {
    expect(displayConversationName('新的会话', t)).toBe('chat.untitledConversation')
    expect(isConversationNameSentinel('新的会话')).toBe(true)
    expect(isConversationNameSentinel('New Conversation')).toBe(true)
    expect(isConversationNameSentinel('整理周报')).toBe(false)
  })

  it('哨兵名优先用首条用户消息，再兜底「新对话」', () => {
    expect(
      resolveSessionDisplayName({ name: 'New Conversation', human_message: '  春天那篇短文呢  ' }, t),
    ).toBe('春天那篇短文呢')
    expect(
      resolveSessionDisplayName({ name: 'New Conversation', human_message: '' }, t),
    ).toBe('chat.untitledConversation')
    expect(resolveSessionDisplayName({ name: '整理周报', human_message: '随便' }, t)).toBe(
      '整理周报',
    )
  })

  it('首条消息摘要过长时截断', () => {
    const preview = resolveSessionDisplayName(
      { name: 'New Conversation', human_message: '一'.repeat(80) },
      t,
      10,
    )
    expect(preview).toBe('一'.repeat(10) + '…')
  })
})
