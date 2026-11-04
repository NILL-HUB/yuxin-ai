import { describe, expect, it } from 'vitest'
import {
  DEFAULT_CONVERSATION_NAME,
  displayConversationName,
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
