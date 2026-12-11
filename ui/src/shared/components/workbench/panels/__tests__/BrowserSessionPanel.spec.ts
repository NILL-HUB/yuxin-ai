/**
 * 浏览器会话作业面：画面轮询只读，手动后退/刷新/打开网址复用同一 worker 会话。
 *
 * 这里守住两条容易回归的边界：
 * 1. 会话已结束（no_session）时必须停止轮询，不能每 2s 白打后端；
 * 2. 工具栏操作必须打到会话 action 接口，而不是另开一条浏览器执行链。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'

const mocks = vi.hoisted(() => ({
  getBrowserSessionSnapshot: vi.fn(),
  getBrowserSessionHandoff: vi.fn(),
  continueBrowserSessionHandoff: vi.fn(),
  executeBrowserSessionAction: vi.fn(),
  closeBrowserSession: vi.fn(),
}))

vi.mock('@/shared/services/browser-session', () => mocks)

import BrowserSessionPanel from '../BrowserSessionPanel.vue'

const mountPanel = () =>
  mount(BrowserSessionPanel, {
    props: {
      payload: {
        type: 'browser_session',
        id: 'conv-1',
        device_id: 'device-1',
      },
    },
    global: {
      stubs: { 'a-input': true },
    },
  })

describe('BrowserSessionPanel', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    mocks.getBrowserSessionSnapshot.mockResolvedValue({
      ok: true,
      session_id: 'conv-1',
      url: 'https://example.com/login',
      title: 'Example 登录',
      image_data_url: 'data:image/png;base64,AAAA',
    })
    mocks.getBrowserSessionHandoff.mockResolvedValue({
      ok: true,
      active: false,
      session_id: 'conv-1',
    })
    mocks.continueBrowserSessionHandoff.mockResolvedValue({ ok: true })
    mocks.executeBrowserSessionAction.mockResolvedValue({ ok: true })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('renders the current page title and screenshot', async () => {
    const wrapper = mountPanel()
    await flushPromises()

    expect(mocks.getBrowserSessionSnapshot).toHaveBeenCalledWith(
      'conv-1',
      'device-1',
      '',
    )
    expect(wrapper.get('.wb-browser__title').text()).toBe('Example 登录')
    expect(wrapper.get('.wb-browser__image').attributes('src')).toBe(
      'data:image/png;base64,AAAA',
    )
    wrapper.unmount()
  })

  it('routes toolbar actions through the browser session action api', async () => {
    const wrapper = mountPanel()
    await flushPromises()

    await wrapper.get('a-button[title="后退"]').trigger('click')
    await flushPromises()

    expect(mocks.executeBrowserSessionAction).toHaveBeenCalledWith(
      'conv-1',
      { action: 'back', url: '', tab: '' },
      'device-1',
    )
    wrapper.unmount()
  })

  it('stops polling once the session is gone', async () => {
    mocks.getBrowserSessionSnapshot.mockResolvedValue({
      ok: false,
      error_code: 'no_session',
      error: '会话不存在',
    })
    const wrapper = mountPanel()
    await flushPromises()
    expect(mocks.getBrowserSessionSnapshot).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(6000)
    await nextTick()

    expect(mocks.getBrowserSessionSnapshot).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('浏览器会话已结束')
    wrapper.unmount()
  })

  it('maps a screenshot click back to viewport coordinates', async () => {
    const wrapper = mountPanel()
    await flushPromises()

    const image = wrapper.get('.wb-browser__image').element as HTMLImageElement
    // 截图被缩到 640x400 显示；默认 viewport 1280x800，点击 (320,200) 应换算成 (640,400)
    Object.defineProperty(image, 'clientWidth', { configurable: true, value: 640 })
    Object.defineProperty(image, 'clientHeight', { configurable: true, value: 400 })
    const click = new MouseEvent('click', { bubbles: true })
    Object.defineProperty(click, 'offsetX', { configurable: true, value: 320 })
    Object.defineProperty(click, 'offsetY', { configurable: true, value: 200 })
    image.dispatchEvent(click)
    await flushPromises()

    expect(mocks.executeBrowserSessionAction).toHaveBeenCalledWith(
      'conv-1',
      { action: 'click_xy', x: 640, y: 400, tab: '' },
      'device-1',
    )
    wrapper.unmount()
  })

  it('sends key presses through the same session action api', async () => {
    const wrapper = mountPanel()
    await flushPromises()

    await wrapper.get('a-button[title="按键 Enter"]').trigger('click')
    await flushPromises()

    expect(mocks.executeBrowserSessionAction).toHaveBeenCalledWith(
      'conv-1',
      { action: 'press_key', key: 'Enter', tab: '' },
      'device-1',
    )
    wrapper.unmount()
  })

  it('shows the handoff card and continues through the session api', async () => {
    mocks.getBrowserSessionHandoff.mockResolvedValue({
      ok: true,
      active: true,
      session_id: 'conv-1',
      confirmation_id: 'cf-1',
      reason: '请完成验证码',
    })
    const wrapper = mountPanel()
    await flushPromises()

    expect(wrapper.text()).toContain('需要你完成页面操作')
    expect(wrapper.text()).toContain('请完成验证码')

    await wrapper.get('[data-testid="browser-handoff-continue"]').trigger('click')
    await flushPromises()

    expect(mocks.continueBrowserSessionHandoff).toHaveBeenCalledWith('conv-1')
    wrapper.unmount()
  })

  it('shows the read-only and origin-restricted policy tags', async () => {
    mocks.getBrowserSessionSnapshot.mockResolvedValue({
      ok: true,
      session_id: 'conv-1',
      url: 'https://example.com',
      title: 'Example',
      image_data_url: 'data:image/png;base64,AAAA',
      policy: { read_only: true, allowed_origins: [] },
    })
    const readonlyWrapper = mountPanel()
    await flushPromises()
    expect(readonlyWrapper.text()).toContain('只读')
    readonlyWrapper.unmount()

    mocks.getBrowserSessionSnapshot.mockResolvedValue({
      ok: true,
      session_id: 'conv-1',
      url: 'https://example.com',
      title: 'Example',
      image_data_url: 'data:image/png;base64,AAAA',
      policy: { read_only: false, allowed_origins: ['https://example.com'] },
    })
    const originWrapper = mountPanel()
    await flushPromises()
    expect(originWrapper.text()).toContain('仅限指定站点')
    originWrapper.unmount()
  })

  it('switches tabs through the snapshot query', async () => {
    mocks.getBrowserSessionSnapshot.mockImplementation(
      (_sessionId: string, _deviceId: string, tab: string) =>
        Promise.resolve({
          ok: true,
          session_id: 'conv-1',
          tab: tab || 'default',
          image_data_url: 'data:image/png;base64,AAAA',
          tabs: [
            { id: 'default', title: 'A' },
            { id: 'tab-2', title: 'B' },
          ],
        }),
    )
    const wrapper = mountPanel()
    await flushPromises()

    expect(wrapper.findAll('.wb-browser__tab')).toHaveLength(2)
    await wrapper.findAll('.wb-browser__tab')[1].trigger('click')
    await flushPromises()

    expect(mocks.getBrowserSessionSnapshot).toHaveBeenLastCalledWith(
      'conv-1',
      'device-1',
      'tab-2',
    )
    wrapper.unmount()
  })
})
