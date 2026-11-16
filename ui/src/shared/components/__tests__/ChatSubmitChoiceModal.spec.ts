import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ChatSubmitChoiceModal from '../ChatSubmitChoiceModal.vue'

const mountChoice = (props: Record<string, unknown> = {}) =>
  mount(ChatSubmitChoiceModal, {
    global: {
      stubs: {
        'a-modal': {
          props: ['visible', 'title'],
          template: '<div v-if="visible" class="modal-stub"><slot /></div>',
        },
      },
    },
    props: { visible: true, ...props },
  })

describe('ChatSubmitChoiceModal.vue', () => {
  it('renders both options and emits queue on the recommended option', async () => {
    const wrapper = mountChoice()

    expect(wrapper.text()).toContain('排队等待')
    expect(wrapper.text()).toContain('立即发送（打断）')

    await wrapper.get('[data-test="chat-choice-queue"]').trigger('click')
    expect(wrapper.emitted('queue')).toHaveLength(1)
    expect(wrapper.emitted('interrupt')).toBeUndefined()
  })

  it('emits interrupt on the interrupt option', async () => {
    const wrapper = mountChoice()
    await wrapper.get('[data-test="chat-choice-interrupt"]').trigger('click')
    expect(wrapper.emitted('interrupt')).toHaveLength(1)
  })

  it('shows a custom running hint and hides when not visible', () => {
    const wrapper = mountChoice({ runningHint: '正在生成视频' })
    expect(wrapper.text()).toContain('正在生成视频')

    const hidden = mountChoice({ visible: false })
    expect(hidden.find('.modal-stub').exists()).toBe(false)
  })
})
