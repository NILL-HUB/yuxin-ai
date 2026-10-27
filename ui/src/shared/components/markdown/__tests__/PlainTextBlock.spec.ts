import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import PlainTextBlock from '../PlainTextBlock.vue'

describe('PlainTextBlock', () => {
  it('preserves line breaks instead of collapsing whitespace', () => {
    const wrapper = mount(PlainTextBlock, {
      props: { content: '第一行\n第二行\n\n空行之后' },
    })

    expect(wrapper.text()).toBe('第一行\n第二行\n\n空行之后')
    expect(wrapper.classes()).toContain('plain-text-block')
  })

  it('supports mono and line clamp options', () => {
    const wrapper = mount(PlainTextBlock, {
      props: { content: 'line1\nline2', mono: true, lineClamp: 2 },
    })

    expect(wrapper.classes()).toContain('plain-text-block--mono')
    expect(wrapper.attributes('style')).toContain('-webkit-line-clamp: 2')
  })
})
