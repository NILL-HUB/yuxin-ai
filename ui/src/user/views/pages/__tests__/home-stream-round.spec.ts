import { describe, expect, it } from 'vitest'

import { shouldBlockSubmit } from '../home-stream-round'

describe('shouldBlockSubmit', () => {
  it('does not block when no round is running', () => {
    expect(
      shouldBlockSubmit({
        isChatLoading: false,
        activeRequestId: 0,
        activeConversationId: '',
        selectedConversationId: '',
      }),
    ).toBe(false)
  })

  it('blocks a new submit inside the same conversation', () => {
    expect(
      shouldBlockSubmit({
        isChatLoading: true,
        activeRequestId: 7,
        activeConversationId: 'conv-a',
        selectedConversationId: 'conv-a',
      }),
    ).toBe(true)
  })

  it('allows submitting after switching to another conversation', () => {
    // 用户切到别的会话：旧轮次仍在后台收尾，但不得阻塞新会话提问
    expect(
      shouldBlockSubmit({
        isChatLoading: true,
        activeRequestId: 7,
        activeConversationId: 'conv-a',
        selectedConversationId: 'conv-b',
      }),
    ).toBe(false)
  })

  it('allows submitting in a brand-new conversation while an old round runs', () => {
    expect(
      shouldBlockSubmit({
        isChatLoading: true,
        activeRequestId: 7,
        activeConversationId: 'conv-a',
        selectedConversationId: '',
      }),
    ).toBe(false)
  })

  it('does not block when the round was abandoned (request id reset)', () => {
    expect(
      shouldBlockSubmit({
        isChatLoading: true,
        activeRequestId: 0,
        activeConversationId: '',
        selectedConversationId: 'conv-a',
      }),
    ).toBe(false)
  })
})
