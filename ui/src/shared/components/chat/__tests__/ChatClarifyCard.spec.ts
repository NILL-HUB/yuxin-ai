import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import ChatClarifyCard from '../ChatClarifyCard.vue'

const prompt = {
  reason: 'ambiguous_query',
  query: '这样搭配着行吗',
  options: [
    { id: 'A', label: '用户每天早上喝一杯无糖燕麦拿铁' },
    { id: 'B', label: '我今天早餐吃了两个水煮蛋' },
  ],
}

const mountCard = () =>
  mount(ChatClarifyCard, {
    props: { prompt },
    global: {
      mocks: { $t: (k: string) => k },
      stubs: {},
    },
  })

describe('ChatClarifyCard', () => {
  it('renders two options and the custom entry', () => {
    const wrapper = mountCard()
    expect(wrapper.find('[data-testid="chat-clarify-card"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="clarify-option-A"]').text()).toContain('燕麦拿铁')
    expect(wrapper.find('[data-testid="clarify-option-B"]').text()).toContain('水煮蛋')
    expect(wrapper.find('[data-testid="clarify-custom"]').exists()).toBe(true)
  })

  it('emits select with the clicked option', async () => {
    const wrapper = mountCard()
    await wrapper.find('[data-testid="clarify-option-B"]').trigger('click')
    const emitted = wrapper.emitted('select')
    expect(emitted?.[0]?.[0]).toMatchObject({ id: 'B', label: prompt.options[1].label })
  })

  it('emits custom when clicking the third entry', async () => {
    const wrapper = mountCard()
    await wrapper.find('[data-testid="clarify-custom"]').trigger('click')
    expect(wrapper.emitted('custom')).toHaveLength(1)
  })
})
