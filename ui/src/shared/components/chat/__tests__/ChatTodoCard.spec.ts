import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ChatTodoCard from '../ChatTodoCard.vue'

const mountCard = () =>
  mount(ChatTodoCard, {
    props: {
      steps: [
        { text: '执行 `npm test` 并**修复**失败', status: 'success' },
        { text: '等待审核', status: 'pending' },
      ],
    },
    global: { stubs: { 'icon-list': true, 'icon-down': true } },
  })

describe('ChatTodoCard', () => {
  it('renders step text as inline markdown while keeping layout and status labels', async () => {
    const wrapper = mountCard()

    await wrapper.get('.chat-card__head').trigger('click')

    const first = wrapper.findAll('.chat-todo-card__item')[0]!
    const text = first.get('.chat-todo-card__text')

    expect(text.element.tagName).toBe('SPAN')
    expect(text.classes()).toContain('markdown-inline')
    expect(text.find('code').text()).toBe('npm test')
    expect(text.find('strong').text()).toBe('修复')
    expect(text.find('p').exists()).toBe(false)
    expect(first.get('.chat-todo-card__state').text().length).toBeGreaterThan(0)
  })

  it('filters empty steps and keeps the status dot per step', async () => {
    const wrapper = mount(ChatTodoCard, {
      props: {
        steps: [
          { text: '  ', status: 'pending' },
          { text: '已完成步骤', status: 'success' },
        ],
      },
      global: { stubs: { 'icon-list': true, 'icon-down': true } },
    })

    await wrapper.get('.chat-card__head').trigger('click')

    expect(wrapper.findAll('.chat-todo-card__item')).toHaveLength(1)
    expect(wrapper.find('.chat-todo-card__dot--success').exists()).toBe(true)
  })
})
