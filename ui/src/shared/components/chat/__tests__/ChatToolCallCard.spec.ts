import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import ChatToolCallCard from '@/shared/components/chat/ChatToolCallCard.vue'

// 2026-10-14：工具可声明「需要用户当场做个动作」（user_action），对话内渲染成可点击卡片。
// 背景：平台登录入口此前只在「本地设备」面板里，用户根本找不到；瞬时动作应当出现在
// 用户注意力所在处（这条消息上）。

const platformLogin = vi.fn()
const ButtonStub = {
  name: 'AButton',
  props: ['loading', 'type', 'size', 'disabled'],
  emits: ['click'],
  template: '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
}

const payload = (userAction?: Record<string, unknown>) => ({
  stage: 'tool',
  status: 'success',
  tool_label: '平台登录态',
  event_id: 'e1',
  user_action: userAction,
})

describe('ChatToolCallCard user_action', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    Object.defineProperty(window, 'yujianwoDesktop', {
      value: { platformLogin },
      configurable: true,
    })
  })

  it('renders an inline login card and triggers the desktop sign-in', async () => {
    platformLogin.mockResolvedValue({ ok: true })
    const wrapper = mount(ChatToolCallCard, {
      props: {
        payload: payload({ type: 'platform_login', platform: 'xhs', platform_name: '小红书' }),
      },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('需要先登录小红书')
    const button = wrapper.find('[data-test="chat-tool-call-action"] button')
    expect(button.exists()).toBe(true)
    await button.trigger('click')
    await flushPromises()

    expect(platformLogin).toHaveBeenCalledWith('xhs', { wait: false })
    // 非阻塞：点完只是「窗口已打开」，登录态等推送/轮询——卡片先提示扫码
    expect(wrapper.text()).toContain('请用手机 App 扫码')
  })

  it('shows a readable note when the user closes the sign-in window', async () => {
    let pushResult: ((payload: Record<string, unknown>) => void) | null = null
    Object.defineProperty(window, 'yujianwoDesktop', {
      value: {
        platformLogin,
        platformSessions: vi.fn().mockResolvedValue({ sessions: [] }),
        onPlatformLoginResult: (cb: (payload: Record<string, unknown>) => void) => {
          pushResult = cb
          return () => {
            pushResult = null
          }
        },
      },
      configurable: true,
    })
    platformLogin.mockResolvedValue({ ok: true, opened: true })
    const wrapper = mount(ChatToolCallCard, {
      props: { payload: payload({ type: 'platform_login', platform: 'xhs', platform_name: '小红书' }) },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()
    await wrapper.find('[data-test="chat-tool-call-action"] button').trigger('click')
    await flushPromises()

    // 关窗是终态：必须由推送告知（轮询只会一直看到「未登录」）
    expect(pushResult).toBeTruthy()
    pushResult!({ platform: 'xhs', logged_in: false, reason: 'window_closed' })
    await flushPromises()

    expect(wrapper.text()).toContain('已取消登录')
  })

  it('explains that sign-in needs the desktop app when no bridge exists', async () => {
    Object.defineProperty(window, 'yujianwoDesktop', { value: undefined, configurable: true })
    const wrapper = mount(ChatToolCallCard, {
      props: { payload: payload({ type: 'platform_login', platform: 'xhs', platform_name: '小红书' }) },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('需要在桌面客户端里完成')
  })

  it('renders a clarification question with clickable options', async () => {
    const wrapper = mount(ChatToolCallCard, {
      props: {
        payload: payload({
          type: 'clarify',
          question: '你要整理哪一份会议记录？',
          options: ['产品评审', '周会'],
          allow_free_text: false,
        }),
      },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()

    expect(wrapper.find('[data-test="chat-tool-call-clarify"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('你要整理哪一份会议记录？')
    const options = wrapper.findAll('.chat-tool-call__clarify-option')
    expect(options).toHaveLength(2)
    await options[0].trigger('click')
    expect(wrapper.emitted('send')?.[0]).toEqual(['产品评审'])
  })

  it('renders a model-generated clarification question as markdown', async () => {
    const wrapper = mount(ChatToolCallCard, {
      props: {
        payload: payload({
          type: 'clarify',
          question: [
            '请选择要整理的记录：',
            '',
            '- **产品评审**',
            '- 周会',
            '',
            '```json',
            '{"type":"meeting"}',
            '```',
          ].join('\n'),
          options: ['产品评审', '周会'],
        }),
      },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()

    const question = wrapper.get('[data-test="chat-tool-call-clarify-question"]')
    expect(question.find('ul').exists()).toBe(true)
    expect(question.findAll('li')).toHaveLength(2)
    expect(question.find('strong').text()).toBe('产品评审')
    expect(question.find('.md-code-block').exists()).toBe(true)
    expect(question.text()).not.toContain('```')
  })

  it('keeps clarification option labels as plain text', async () => {
    const wrapper = mount(ChatToolCallCard, {
      props: {
        payload: payload({
          type: 'clarify',
          question: '选一个',
          options: ['**不要加粗**', '`不要代码`'],
        }),
      },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()

    const options = wrapper.findAll('.chat-tool-call__clarify-option')
    expect(options[0].text()).toBe('**不要加粗**')
    expect(options[1].text()).toBe('`不要代码`')
    expect(options[0].find('strong').exists()).toBe(false)
    expect(options[1].find('code').exists()).toBe(false)
  })

  it('shows a free-text hint when clarification has no options', async () => {
    const wrapper = mount(ChatToolCallCard, {
      props: {
        payload: payload({
          type: 'clarify',
          question: '你希望提醒到哪个渠道？',
          options: [],
          allow_free_text: true,
        }),
      },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('你希望提醒到哪个渠道？')
    expect(wrapper.text()).toContain('也可以直接在下方输入')
  })

  it('renders no action area for ordinary tool calls', async () => {
    const wrapper = mount(ChatToolCallCard, {
      props: { payload: payload() },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()

    expect(wrapper.find('[data-test="chat-tool-call-action"]').exists()).toBe(false)
  })
})

describe('ChatToolCallCard 二维码镜像', () => {
  const sessions = vi.fn()
  let loginPush: ((payload: Record<string, unknown>) => void) | null = null
  beforeEach(() => {
    vi.clearAllMocks()
    loginPush = null
    Object.defineProperty(window, 'yujianwoDesktop', {
      value: {
        platformLogin,
        platformSessions: sessions,
        onPlatformLoginResult: (cb: (payload: Record<string, unknown>) => void) => {
          loginPush = cb
          return () => {
            loginPush = null
          }
        },
      },
      configurable: true,
    })
  })

  it('shows the QR mirrored by the desktop and collapses after login', async () => {
    platformLogin.mockResolvedValue({ ok: true, opened: true })
    sessions.mockResolvedValue({
      sessions: [
        { platform: 'xhs', logged_in: false, qr_image: 'data:image/png;base64,AAA' },
      ],
    })
    const wrapper = mount(ChatToolCallCard, {
      props: { payload: payload({ type: 'platform_login', platform: 'xhs', platform_name: '小红书' }) },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()
    await wrapper.find('[data-test="chat-tool-call-action"] button').trigger('click')
    await flushPromises()

    // 桌面端上报的二维码被镜像到对话内（用户直接扫卡片上的码）
    const qr = wrapper.find('[data-test="chat-tool-call-qr"]')
    expect(qr.exists()).toBe(true)
    expect(qr.attributes('src')).toContain('data:image/png;base64')

    // 登录成功由推送告知 → 收起二维码并给出结论
    loginPush!({ platform: 'xhs', logged_in: true })
    await flushPromises()

    expect(wrapper.find('[data-test="chat-tool-call-qr"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('小红书 已登录')
  }, 15000)
})
