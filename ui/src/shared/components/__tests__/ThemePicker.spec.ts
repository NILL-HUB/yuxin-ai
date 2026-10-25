import { beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ThemePicker from '@/shared/components/ThemePicker.vue'

const stubs = {
  'icon-moon-fill': true,
  'icon-sun-fill': true,
  'icon-check': true,
  'icon-down': true,
}

describe('ThemePicker', () => {
  beforeEach(() => {
    localStorage.clear()
    document.documentElement.removeAttribute('data-theme')
    document.body.removeAttribute('arco-theme')
  })

  it('renders four skins (粉白/粉暗/蓝白/蓝暗) and applies the clicked one', async () => {
    const wrapper = mount(ThemePicker, { global: { stubs } })
    const cards = wrapper.findAll('.tp-card')
    expect(cards).toHaveLength(4)

    // 第 3 张是商务经典（浅色）
    await cards[2].trigger('click')
    expect(localStorage.getItem('yujianwo-theme')).toBe('business')
    expect(document.documentElement.getAttribute('data-theme')).toBe('business')
    expect(document.body.getAttribute('arco-theme')).toBe('light')

    // 第 4 张是商务暗夜
    await cards[3].trigger('click')
    expect(localStorage.getItem('yujianwo-theme')).toBe('business-dark')
    expect(document.body.getAttribute('arco-theme')).toBe('dark')
  })

  it('keeps admin scope isolated from the user theme', async () => {
    localStorage.setItem('yujianwo-theme', 'barbie')
    const wrapper = mount(ThemePicker, { props: { scope: 'admin' }, global: { stubs } })

    await wrapper.findAll('.tp-card')[3].trigger('click')

    expect(localStorage.getItem('yujianwo-admin-theme')).toBe('business-dark')
    // 用户端键不受影响
    expect(localStorage.getItem('yujianwo-theme')).toBe('barbie')
  })
})
