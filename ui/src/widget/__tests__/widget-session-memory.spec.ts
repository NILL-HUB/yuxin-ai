import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  readLastWidgetConversation,
  rememberWidgetConversation,
} from '@/widget/widget-session-memory'

const STORAGE_KEY = 'yujianwo-widget:last-conversation:v1'

describe('组件会话记忆', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it('没有记忆时返回空串', () => {
    expect(readLastWidgetConversation()).toBe('')
  })

  it('写入后可读回（含首尾空白被裁剪）', () => {
    rememberWidgetConversation('  conv-abc  ')
    expect(readLastWidgetConversation()).toBe('conv-abc')
    expect(window.localStorage.getItem(STORAGE_KEY)).toBe('conv-abc')
  })

  it('传空串等价于清除（用户主动新建会话）', () => {
    rememberWidgetConversation('conv-abc')
    rememberWidgetConversation('')
    expect(readLastWidgetConversation()).toBe('')
    expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull()
  })

  it('localStorage 写入抛错时静默降级，不向上冒泡', () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceededError')
    })
    expect(() => rememberWidgetConversation('conv-x')).not.toThrow()
    setItem.mockRestore()
  })

  it('localStorage 读取抛错时返回空串', () => {
    const getItem = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('SecurityError')
    })
    expect(readLastWidgetConversation()).toBe('')
    getItem.mockRestore()
  })
})
