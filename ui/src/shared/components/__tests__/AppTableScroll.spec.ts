import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import AppTableScroll from '@/shared/components/AppTableScroll.vue'

function stubLayout(el: HTMLElement, scrollWidth: number, clientWidth: number) {
  Object.defineProperty(el, 'scrollWidth', { configurable: true, get: () => scrollWidth })
  Object.defineProperty(el, 'clientWidth', { configurable: true, get: () => clientWidth })
}

describe('AppTableScroll', () => {
  it('renders slot content and keeps the sticky bar hidden without horizontal overflow', async () => {
    const wrapper = mount(AppTableScroll, {
      slots: { default: '<p class="content">内容</p>' },
    })
    await nextTick()

    expect(wrapper.find('.content').text()).toBe('内容')
    const bar = wrapper.find('.app-table-scroll__bar')
    expect(bar.exists()).toBe(true)
    expect((bar.element as HTMLElement).style.display).toBe('none')
  })

  it('detects an overflowing scroller, hides its native bar and shows the sticky synced bar', async () => {
    const wrapper = mount(AppTableScroll, {
      slots: { default: '<div class="overflow-x-auto wide"><table /></div>' },
    })
    await nextTick()
    const scroller = wrapper.find('.wide').element as HTMLElement
    scroller.style.overflowX = 'auto'
    stubLayout(scroller, 900, 300)

    // 触发重新测量（组件监听 window resize）
    window.dispatchEvent(new Event('resize'))
    await nextTick()
    await nextTick()

    expect(scroller.classList.contains('app-table-scroll__native-hidden')).toBe(true)
    const bar = wrapper.find('.app-table-scroll__bar').element as HTMLElement
    expect(bar.style.display).not.toBe('none')
    expect(wrapper.find('.app-table-scroll__spacer').attributes('style')).toContain('width: 900px')

    // 同步滚动条 → 内部滚动容器
    let scrollerLeft = 0
    Object.defineProperty(scroller, 'scrollLeft', {
      configurable: true,
      get: () => scrollerLeft,
      set: (v: number) => { scrollerLeft = v },
    })
    let barLeft = 0
    Object.defineProperty(bar, 'scrollLeft', {
      configurable: true,
      get: () => barLeft,
      set: (v: number) => { barLeft = v },
    })
    barLeft = 120
    bar.dispatchEvent(new Event('scroll'))
    expect(scrollerLeft).toBe(120)

    // 内部滚动容器 → 同步滚动条
    scrollerLeft = 260
    scroller.dispatchEvent(new Event('scroll'))
    expect(barLeft).toBe(260)
  })
})
