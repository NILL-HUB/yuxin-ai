import { describe, expect, it } from 'vitest'
import { defineComponent, h } from 'vue'
import { mount } from '@vue/test-utils'
import { Button } from '@arco-design/web-vue'

import ChatComposer from '../ChatComposer.vue'

const DropdownStub = defineComponent({
  name: 'ADropdown',
  setup(_props, { slots }) {
    return () => h('div', { class: 'voice-menu' }, [slots.default?.(), slots.content?.()])
  },
})

const DoptionStub = defineComponent({
  name: 'ADoption',
  emits: ['click'],
  setup(_props, { emit, slots }) {
    return () =>
      h(
        'button',
        { type: 'button', class: 'voice-menu-item', onClick: () => emit('click') },
        slots.default?.(),
      )
  },
})

describe('ChatComposer.vue', () => {
  it('renders upload button and emits upload when enabled', async () => {
    const wrapper = mount(ChatComposer, {
      props: {
        modelValue: '',
        showUploadButton: true,
      },
    })

    const uploadButton = wrapper.get('button[aria-label="上传图片"]')
    expect(uploadButton.attributes('disabled')).toBeUndefined()

    await uploadButton.trigger('click')

    expect(wrapper.emitted('upload')).toEqual([[]])
  })

  it('keeps upload button visible but disabled when upload is locked', async () => {
    const wrapper = mount(ChatComposer, {
      props: {
        modelValue: '',
        showUploadButton: true,
        uploadDisabled: true,
        uploadDisabledTitle: '当前公共应用预览链路暂不支持图片输入',
      },
    })

    const uploadButton = wrapper.get('button[aria-label="上传图片"]')
    expect(uploadButton.attributes('disabled')).toBeDefined()
    expect(uploadButton.attributes('title')).toBe('当前公共应用预览链路暂不支持图片输入')

    await uploadButton.trigger('click')

    expect(wrapper.emitted('upload')).toBeUndefined()
  })

  it('accepts dropped image files and emits file-change', async () => {
    const wrapper = mount(ChatComposer, {
      props: {
        modelValue: '',
        showUploadButton: true,
      },
    })

    const shell = wrapper.get('.chat-composer__shell')
    const file = new File(['image-bytes'], 'dragged.png', { type: 'image/png' })

    await shell.trigger('dragover', {
      dataTransfer: {
        files: [file],
      },
    })
    expect(shell.classes()).toContain('chat-composer__shell--drag-over')

    await shell.trigger('drop', {
      dataTransfer: {
        files: [file],
      },
    })

    const emitted = wrapper.emitted('file-change')
    expect(emitted).toHaveLength(1)
    expect((emitted?.[0]?.[0] as Event).target).toMatchObject({
      value: '',
    })
    expect(((emitted?.[0]?.[0] as Event).target as { files?: File[] }).files?.[0]).toBe(file)
  })

  it('turns the submit button into a stop button while streaming', async () => {
    const wrapper = mount(ChatComposer, {
      props: { modelValue: 'hi', streaming: true },
    })

    const stopButton = wrapper.get('[data-test="chat-composer-stop"]')
    expect(stopButton.attributes('title')).toContain('停止生成')

    await stopButton.trigger('click')
    expect(wrapper.emitted('stop')).toHaveLength(1)
    expect(wrapper.emitted('submit')).toBeUndefined()
  })

  it('keeps both send and stop available while streaming when explicitly allowed', async () => {
    const wrapper = mount(ChatComposer, {
      props: {
        modelValue: 'hi',
        streaming: true,
        allowSubmitWhileStreaming: true,
        submitLoading: true,
      },
    })

    const sendButton = wrapper.get('[data-test="chat-composer-send"]')
    const stopButton = wrapper.get('[data-test="chat-composer-stop"]')
    // 流式中允许插话：本轮仍在执行不能把发送按钮禁掉
    expect(sendButton.attributes('disabled')).toBeUndefined()

    await sendButton.trigger('click')
    expect(wrapper.emitted('submit')).toHaveLength(1)

    await stopButton.trigger('click')
    expect(wrapper.emitted('stop')).toHaveLength(1)
  })

  it('renders queued messages and emits remove / resume', async () => {
    const wrapper = mount(ChatComposer, {
      props: {
        modelValue: '',
        queuedMessages: [
          {
            id: 'q1',
            conversation_id: 'conv-1',
            query: '排队任务一',
            image_urls: [],
            device_id: null,
            reasoning_effort: '',
            created_by: 'a',
            created_at: '',
          },
          {
            id: 'q2',
            conversation_id: 'conv-1',
            query: '排队任务二',
            image_urls: [],
            device_id: null,
            reasoning_effort: '',
            created_by: 'a',
            created_at: '',
          },
        ],
        queuePaused: true,
      },
      global: { components: { 'a-button': Button } },
    })

    expect(wrapper.get('[data-test="chat-queue-bar"]').text()).toContain('排队 2 条')
    expect(wrapper.text()).toContain('排队任务一')

    const removeButtons = wrapper.findAll('.chat-queue__item button')
    expect(removeButtons).toHaveLength(2)
    await removeButtons[0]!.trigger('click')
    expect(wrapper.emitted('remove-queued')?.[0]).toEqual(['q1'])

    await wrapper.get('[data-test="chat-queue-resume"]').trigger('click')
    expect(wrapper.emitted('resume-queue')).toHaveLength(1)
  })

  it('hides the queue bar when nothing is queued', () => {
    const wrapper = mount(ChatComposer, { props: { modelValue: '' } })
    expect(wrapper.find('[data-test="chat-queue-bar"]').exists()).toBe(false)
  })

  it('opens a two-option voice menu when multiple voice modes are enabled', async () => {
    const wrapper = mount(ChatComposer, {
      props: {
        modelValue: '',
        showVoiceButton: true,
        voiceModes: ['interactive', 'transcribe'],
      },
      global: { stubs: { 'a-dropdown': DropdownStub, 'a-doption': DoptionStub } },
    })

    const items = wrapper.findAll('.voice-menu-item')
    expect(items).toHaveLength(2)

    await items[0]!.trigger('click')
    expect(wrapper.emitted('voice-interactive')).toEqual([[]])

    await items[1]!.trigger('click')
    expect(wrapper.emitted('start-record')).toEqual([[]])
  })
  /**
   * 附件入口只有一个（2026-12-04 用户反馈：三个按钮冗余、`+` 只能传图片）。
   * 这条断言防回退——再长出第二/第三个上传按钮就失败。
   */
  it('renders exactly one attachment entry that accepts any file type', () => {
    const wrapper = mount(ChatComposer, { props: { modelValue: '' } })

    const fileInputs = wrapper.findAll('input[type="file"]')
    expect(fileInputs).toHaveLength(1)
    // 刻意不设 accept：用户要传什么就传什么
    expect(fileInputs[0]!.attributes('accept')).toBeUndefined()
    expect(fileInputs[0]!.attributes('multiple')).toBeDefined()

    // 旧的三按钮 title 不应再出现在工具行
    const toolbar = wrapper.get('.chat-composer__toolbar')
    expect(toolbar.html()).not.toContain('上传语音')
    expect(toolbar.html()).not.toContain('上传视频')
  })

  it('emits file-change with the selected files', async () => {
    const wrapper = mount(ChatComposer, { props: { modelValue: '' } })
    const input = wrapper.get('input[type="file"]')
    const file = new File(['x'], 'report.pdf', { type: 'application/pdf' })

    Object.defineProperty(input.element, 'files', { value: [file], configurable: true })
    await input.trigger('change')

    const events = wrapper.emitted('file-change')
    expect(events).toHaveLength(1)
  })
})
