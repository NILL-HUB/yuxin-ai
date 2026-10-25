import { beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ThemePicker from '@/shared/components/ThemePicker.vue'

const stubs = {
  'icon-moon-fill': true,
  'icon-sun-fill': true,
  'icon-check': true,
  'icon-down': true,
}

/**
 * grid 形态渲染两个维度：前两张是色系（粉/蓝），后两张是明暗（浅/深）。
 * 两个维度正交：切色系保留明暗，切明暗保留色系。
 */
describe('ThemePicker', () => {
  beforeEach(() => {
    localStorage.clear()
    document.documentElement.removeAttribute('data-theme')
    document.body.removeAttribute('arco-theme')
  })

  it('switches scheme and mode independently', async () => {
    const wrapper = mount(ThemePicker, { global: { stubs } })
    const cards = wrapper.findAll('.tp-card')
    expect(cards).toHaveLength(4)

    // 色系：粉 → 商务蓝
    await cards[1].trigger('click')
    expect(localStorage.getItem('yujianwo-theme')).toBe('business')
    expect(document.documentElement.getAttribute('data-theme')).toBe('business')

    // 明暗：浅 → 深（保留商务蓝）
    await cards[3].trigger('click')
    expect(localStorage.getItem('yujianwo-theme')).toBe('business-dark')
    expect(document.body.getAttribute('arco-theme')).toBe('dark')

    // 色系：商务蓝 → 粉（保留深色）
    await cards[0].trigger('click')
    expect(localStorage.getItem('yujianwo-theme')).toBe('barbie-dark')
    expect(document.body.getAttribute('arco-theme')).toBe('dark')
  })

  it('keeps admin scope isolated from the user theme', async () => {
    localStorage.setItem('yujianwo-theme', 'barbie')
    const wrapper = mount(ThemePicker, { props: { scope: 'admin' }, global: { stubs } })

    await wrapper.findAll('.tp-card')[1].trigger('click') // 商务蓝
    expect(localStorage.getItem('yujianwo-admin-theme')).toBe('business')
    // 用户端键不受影响
    expect(localStorage.getItem('yujianwo-theme')).toBe('barbie')
  })
})
