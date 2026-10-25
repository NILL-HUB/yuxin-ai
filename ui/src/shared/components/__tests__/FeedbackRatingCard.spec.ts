import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import FeedbackRatingCard from '../FeedbackRatingCard.vue'

const submitMock = vi.fn()

vi.mock('@/shared/services/conversation', () => ({
  submitMessageFeedback: (...args: unknown[]) => submitMock(...args),
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: { success: vi.fn(), error: vi.fn() },
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))

const stubs = {
  AppButton: {
    props: ['disabled'],
    template: '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
}

describe('FeedbackRatingCard', () => {
  beforeEach(() => {
    submitMock.mockReset()
    submitMock.mockResolvedValue({})
  })

  it('renders five stars and expands comment box after picking a score', async () => {
    const wrapper = mount(FeedbackRatingCard, {
      props: { conversationId: 'c1', messageId: 'm1' },
      global: { stubs },
    })

    const stars = wrapper.findAll('button').filter((b) => b.text() === '☆')
    expect(stars.length).toBe(5)
    // 默认收起为一行，点星后才展开评价输入
    expect(wrapper.find('textarea').exists()).toBe(false)

    await stars[3].trigger('click')

    expect(wrapper.find('textarea').exists()).toBe(true)
    expect(wrapper.text()).toContain('★★★★')
  })

  it('submits score and comment', async () => {
    const wrapper = mount(FeedbackRatingCard, {
      props: { conversationId: 'c1', messageId: 'm1' },
      global: { stubs },
    })

    const stars = wrapper.findAll('button').filter((b) => b.text() === '☆')
    await stars[4].trigger('click')
    await wrapper.find('textarea').setValue('很好用')
    const submit = wrapper
      .findAll('button')
      .find((b) => b.text() === 'chat.messages.ratingSubmit')
    expect(submit).toBeTruthy()
    await submit!.trigger('click')
    await flushPromises()

    expect(submitMock).toHaveBeenCalledWith('c1', 'm1', {
      score: 5,
      comment: '很好用',
    })
    expect(wrapper.emitted('submitted')?.[0]?.[0]).toEqual({
      score: 5,
      comment: '很好用',
    })
  })

  it('shows submitted state when initial score exists', () => {
    const wrapper = mount(FeedbackRatingCard, {
      props: { conversationId: 'c1', messageId: 'm1', initialScore: 3 },
      global: { stubs },
    })

    expect(wrapper.find('textarea').exists()).toBe(false)
    expect(wrapper.text()).toContain('chat.messages.ratingUpdate')
    expect(wrapper.text()).toContain('★★★☆☆')
  })
})
