import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import DesktopTitleBar from '@/shared/components/DesktopTitleBar.vue'
import zhCN from '@/shared/i18n/messages/zh-CN'
import enUS from '@/shared/i18n/messages/en-US'

const makeI18n = () =>
  createI18n({
    legacy: false,
    locale: 'zh-CN',
    fallbackLocale: 'en-US',
    messages: { 'zh-CN': zhCN, 'en-US': enUS },
  })

const bridge = {
  minimize: vi.fn(),
  toggleMaximize: vi.fn(),
  close: vi.fn(),
  isMaximized: vi.fn().mockResolvedValue(false),
  onMaximizedChanged: vi.fn().mockReturnValue(() => {}),
}

describe('DesktopTitleBar', () => {
  afterEach(() => {
    Object.defineProperty(window, 'windowControls', { value: undefined, configurable: true })
    vi.clearAllMocks()
  })

  it('does not render in web runtime without windowControls bridge', () => {
    const wrapper = mount(DesktopTitleBar, { global: { plugins: [makeI18n()] } })
    expect(wrapper.find('[data-desktop-titlebar]').exists()).toBe(false)
  })

  it('renders transparent titlebar without brand text', async () => {
    Object.defineProperty(window, 'windowControls', { value: bridge, configurable: true })
    const wrapper = mount(DesktopTitleBar, { global: { plugins: [makeI18n()] } })
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-desktop-titlebar]').exists()).toBe(true)
    // 2026-12-10：顶部不再显示品牌文字，标题栏完全透明融入页面
    expect(wrapper.text()).not.toContain('钰见我')
    expect(wrapper.findAll('button')).toHaveLength(3)
  })

  it('minimize/toggleMaximize/close call bridge methods', async () => {
    Object.defineProperty(window, 'windowControls', { value: bridge, configurable: true })
    const wrapper = mount(DesktopTitleBar, { global: { plugins: [makeI18n()] } })
    await wrapper.vm.$nextTick()

    const buttons = wrapper.findAll('button')
    expect(buttons).toHaveLength(3)
    await buttons[0].trigger('click')
    expect(bridge.minimize).toHaveBeenCalled()
    await buttons[1].trigger('click')
    expect(bridge.toggleMaximize).toHaveBeenCalled()
    await buttons[2].trigger('click')
    expect(bridge.close).toHaveBeenCalled()
  })

  it('switches maximize button label to restore when maximized', async () => {
    let maximizedCb: ((value: boolean) => void) | undefined
    bridge.onMaximizedChanged.mockImplementation((cb: (value: boolean) => void) => {
      maximizedCb = cb
      return () => {}
    })
    Object.defineProperty(window, 'windowControls', { value: bridge, configurable: true })
    const wrapper = mount(DesktopTitleBar, { global: { plugins: [makeI18n()] } })
    await wrapper.vm.$nextTick()

    maximizedCb?.(true)
    await wrapper.vm.$nextTick()
    expect(wrapper.findAll('button')[1].attributes('aria-label')).toBe(zhCN.desktopTitleBar.restore)
  })
})
