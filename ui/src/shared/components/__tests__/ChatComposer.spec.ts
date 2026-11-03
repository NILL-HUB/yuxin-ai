import { describe, expect, it } from 'vitest'
import { defineComponent, h } from 'vue'
import { mount } from '@vue/test-utils'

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

  it('keeps sending available while streaming when explicitly allowed', async () => {
    const wrapper = mount(ChatComposer, {
      props: { modelValue: 'hi', streaming: true, allowSubmitWhileStreaming: true },
    })

    const sendButton = wrapper.get('[data-test="chat-composer-send"]')
    await sendButton.trigger('click')
    expect(wrapper.emitted('submit')).toHaveLength(1)
    expect(wrapper.emitted('stop')).toBeUndefined()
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
})
