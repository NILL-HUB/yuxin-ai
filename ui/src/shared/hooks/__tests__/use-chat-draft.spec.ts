/**
 * 输入草稿本地持久化。
 *
 * ## 需求来源（2026-12-01 用户反馈）
 *
 * > 「在输入框中输入的消息会被刷新、关闭等动作清空，要重新输入，这是个很麻烦
 * > 的问题，需要把用户输入实时缓存到设备本地，例如我在手机上输入没发出的消息，
 * > 我刷新浏览器，或者关闭 APP 之后再打开就没了，这不行，桌面客户端和电脑 web 同理」
 *
 * ## 本测试锁死的契约
 *
 * 1. 写入后**新实例**能读回（模拟刷新：localStorage 是唯一载体）；
 * 2. 空文本 = 清除（防止「已发出的内容变回草稿」）；
 * 3. 不同 draftKey 互不干扰（首页 / 各会话 / 各应用独立）；
 * 4. 过期草稿（> 7 天）自动失效并清理；
 * 5. `createDraftWriter` 的 cancel 能阻止延迟写入把内容写回来（幽灵输入）；
 * 6. localStorage 写入失败时静默降级（隐私模式不能导致输入框不可用）。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  DRAFT_MAX_AGE_MS,
  clearDraft,
  createDraftWriter,
  readDraft,
  writeDraft,
} from '@/shared/hooks/use-chat-draft'

const KEY = 'test-draft-key'

describe('use-chat-draft', () => {
  beforeEach(() => {
    window.localStorage.clear()
    vi.useRealTimers()
  })

  it('写入后能读回（模拟刷新页面）', () => {
    writeDraft(KEY, '帮我做一个瓷砖报价单')
    // 新一次 read 等价于刷新后重新挂载组件
    expect(readDraft(KEY)).toBe('帮我做一个瓷砖报价单')
  })

  it('空文本等价于清除', () => {
    writeDraft(KEY, '有内容')
    writeDraft(KEY, '   ')
    expect(readDraft(KEY)).toBe('')
  })

  it('clearDraft 清除指定槽位', () => {
    writeDraft(KEY, '内容')
    clearDraft(KEY)
    expect(readDraft(KEY)).toBe('')
  })

  it('不同 draftKey 互不干扰', () => {
    writeDraft('home', '首页的草稿')
    writeDraft('conv:123', '某会话的草稿')

    expect(readDraft('home')).toBe('首页的草稿')
    expect(readDraft('conv:123')).toBe('某会话的草稿')
    expect(readDraft('conv:456')).toBe('')
  })

  it('过期草稿失效并被清理', () => {
    const stale = JSON.stringify({
      text: '七天前的草稿',
      updatedAt: Date.now() - DRAFT_MAX_AGE_MS - 1000,
    })
    window.localStorage.setItem('yujianwo-chat-draft:' + KEY, stale)

    expect(readDraft(KEY)).toBe('')
    // 顺手清掉，避免占配额
    expect(window.localStorage.getItem('yujianwo-chat-draft:' + KEY)).toBeNull()
  })

  it('损坏的 JSON 不影响使用', () => {
    window.localStorage.setItem('yujianwo-chat-draft:' + KEY, '{not json')
    expect(readDraft(KEY)).toBe('')
  })

  it('localStorage 写入失败时静默降级', () => {
    const spy = vi.spyOn(window.localStorage, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceededError')
    })
    expect(() => writeDraft(KEY, '内容')).not.toThrow()
    spy.mockRestore()
  })

  it('超长文本被截断（防挤爆配额）', () => {
    writeDraft(KEY, 'x'.repeat(50000))
    expect(readDraft(KEY).length).toBe(20000)
  })

  describe('createDraftWriter（防抖写入）', () => {
    it('schedule 后 flush 能落盘', () => {
      const writer = createDraftWriter(KEY)
      writer.schedule('防抖内容')
      writer.flush()
      expect(readDraft(KEY)).toBe('防抖内容')
    })

    it('cancel 阻止延迟写入把旧内容写回来（防幽灵输入）', () => {
      // 模拟：用户输入 → 还没到防抖窗口就发送成功并清空
      const writer = createDraftWriter(KEY)
      writer.schedule('已发出的内容')
      writer.cancel()
      clearDraft(KEY)

      writer.flush() // 即使 flush 也不该写入
      expect(readDraft(KEY)).toBe('')
    })

    it('多次 schedule 只落盘最后一次', () => {
      const writer = createDraftWriter(KEY)
      writer.schedule('第一版')
      writer.schedule('第二版')
      writer.schedule('第三版')
      writer.flush()
      expect(readDraft(KEY)).toBe('第三版')
    })

    it('携带 conversationId 写入记录', () => {
      const writer = createDraftWriter(KEY, () => 'conv-abc')
      writer.schedule('带会话 id')
      writer.flush()

      const raw = window.localStorage.getItem('yujianwo-chat-draft:' + KEY)
      expect(raw).toContain('conv-abc')
    })
  })
})
