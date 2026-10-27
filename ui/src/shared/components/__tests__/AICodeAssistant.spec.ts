import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'

const { codeAssistantChat } = vi.hoisted(() => ({
  codeAssistantChat: vi.fn(),
}))

vi.mock('@/shared/services/ai', () => ({ codeAssistantChat }))

import AICodeAssistant from '../AICodeAssistant.vue'

const ButtonStub = {
  name: 'AButton',
  props: ['loading', 'type', 'size', 'disabled', 'shape'],
  emits: ['click'],
  template: '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
}

let rafCallbacks: FrameRequestCallback[] = []

beforeEach(() => {
  rafCallbacks = []
  // 不自动执行：测试要观察「帧回调之前不渲染」
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
    rafCallbacks.push(cb)
    return rafCallbacks.length
  })
  vi.stubGlobal('cancelAnimationFrame', vi.fn())
  codeAssistantChat.mockReset()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

const mountAssistant = () =>
  mount(AICodeAssistant, {
    props: { visible: true, currentCode: '' },
    global: {
      stubs: {
        teleport: true,
        'a-button': ButtonStub,
        'a-spin': true,
        'icon-robot': true,
        'icon-close': true,
        'icon-plus': true,
        'icon-send': true,
      },
    },
  })

const flushFrame = async () => {
  const callbacks = rafCallbacks.splice(0)
  callbacks.forEach((cb) => cb(0))
  await nextTick()
}

describe('AICodeAssistant', () => {
  it('renders streamed AI replies through MarkdownContent', async () => {
    const wrapper = mountAssistant()
    codeAssistantChat.mockImplementation(async (_question, onData) => {
      onData({ data: { content: '```python\nprint(1)\n```' } })
      onData({ data: { content: '\n\n- 第一项\n- 第二项' } })
      return {}
    })

    await wrapper.get('input').setValue('写一个脚本')
    await wrapper.get('input').trigger('keydown.enter')
    await flushPromises()
    await flushFrame()

    const body = wrapper.get('.assistant-markdown')
    expect(body.classes()).toContain('markdown-content')
    expect(body.find('.md-code-block').exists()).toBe(true)
    expect(body.findAll('li')).toHaveLength(2)
    expect(body.text()).toContain('print(1)')

    wrapper.unmount()
  })

  it('coalesces multiple streamed tokens into one animation frame', async () => {
    let resolveChat: (value: unknown) => void = () => {}
    codeAssistantChat.mockImplementation((_question, onData) => {
      onData({ data: { content: '**第一段**' } })
      onData({ data: { content: ' 与第二段' } })
      return new Promise((resolve) => {
        resolveChat = resolve
      })
    })

    const wrapper = mountAssistant()
    await wrapper.get('input').setValue('写一段说明')
    await wrapper.get('input').trigger('keydown.enter')
    await flushPromises()

    // 两个 token 只登记一帧；帧执行前不触发 markdown 全量渲染
    expect(rafCallbacks).toHaveLength(1)
    expect(wrapper.find('.markdown-body').exists()).toBe(false)

    await flushFrame()
    expect(wrapper.find('.markdown-body').exists()).toBe(true)
    expect(wrapper.find('strong').text()).toBe('第一段')
    expect(wrapper.text()).toContain('与第二段')

    resolveChat({})
    await flushPromises()
    wrapper.unmount()
  })
})
