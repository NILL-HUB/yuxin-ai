import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import ChatTerminalCard from '@/shared/components/chat/ChatTerminalCard.vue'
import type { TaskProgressPayload } from '@/shared/views/chat-stream'

const payload = (overrides: Partial<TaskProgressPayload> = {}): TaskProgressPayload => ({
  stage: 'tool',
  status: 'success',
  tool_label: '本机终端',
  event_id: 'e1',
  tool_kind: 'terminal',
  command: 'npm test',
  cwd: 'D:/work',
  shell: 'gitbash',
  exit_code: 0,
  output_preview: 'ok\n2 passed',
  output_lines: 2,
  output_truncated: true,
  summary: '命令执行完成',
  duration_ms: 1200,
  ...overrides,
})

describe('ChatTerminalCard', () => {
  it('renders command, cwd, exit code and bounded output preview', async () => {
    const wrapper = mount(ChatTerminalCard, { props: { payload: payload() } })
    // 终态卡片默认收起（标题行先给摘要），展开后展示命令与输出
    await wrapper.get('button.chat-card__head').trigger('click')
    expect(wrapper.text()).toContain('npm test')
    expect(wrapper.text()).toContain('D:/work')
    expect(wrapper.text()).toContain('gitbash')
    expect(wrapper.text()).toContain('退出码 0')
    expect(wrapper.get('[data-test="chat-terminal-output"]').text()).toContain('2 passed')
    expect(wrapper.text()).toContain('仅显示末尾预览')
  })

  it('shows the command while still running (no output yet)', () => {
    const wrapper = mount(ChatTerminalCard, {
      props: {
        payload: payload({
          status: 'running',
          output_preview: '',
          output_truncated: false,
          exit_code: undefined,
          summary: '',
        }),
      },
    })
    expect(wrapper.text()).toContain('正在执行命令')
    expect(wrapper.text()).toContain('npm test')
  })

  it('uses sandbox wording for code execution', () => {
    const wrapper = mount(ChatTerminalCard, {
      props: { payload: payload({ tool_kind: 'sandbox', summary: '代码执行完成' }) },
    })
    expect(wrapper.text()).toContain('代码执行完成')
  })

  it('marks a failed exit code', async () => {
    const wrapper = mount(ChatTerminalCard, {
      props: { payload: payload({ status: 'error', exit_code: 1, summary: '命令执行失败：退出码 1' }) },
    })
    expect(wrapper.text()).toContain('命令执行失败')
    await wrapper.get('button.chat-card__head').trigger('click')
    expect(wrapper.text()).toContain('退出码 1')
  })

  it('shows a live indicator while partial output is streaming', () => {
    const wrapper = mount(ChatTerminalCard, {
      props: {
        payload: payload({
          status: 'running',
          partial: true,
          output_preview: 'tick-1',
          exit_code: undefined,
          summary: '',
        }),
      },
    })
    expect(wrapper.find('[data-test="chat-terminal-live"]').exists()).toBe(true)
    expect(wrapper.get('[data-test="chat-terminal-output"]').text()).toContain('tick-1')
  })

  it('shows the background badge and emits a stop instruction', async () => {
    const ButtonStub = {
      name: 'AButton',
      emits: ['click'],
      template: "<button @click=\"$emit('click')\"><slot /></button>",
    }
    const wrapper = mount(ChatTerminalCard, {
      props: {
        payload: payload({
          status: 'running',
          background: true,
          task_id: 'bg-123',
          output_preview: 'bg-1',
          exit_code: undefined,
          summary: '后台任务已启动',
        }),
        showStop: true,
      },
      global: { stubs: { 'a-button': ButtonStub } },
    })

    expect(wrapper.find('[data-test="chat-terminal-background"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('后台任务运行中')
    await wrapper.get('[data-test="chat-terminal-stop"]').trigger('click')
    expect(String(wrapper.emitted('send')?.[0]?.[0] || '')).toContain('bg-123')
  })

  it('shows the batch index when the message carried several tool calls', () => {
    const wrapper = mount(ChatTerminalCard, {
      props: { payload: payload({ parallel_index: 2, parallel_total: 3 }) },
    })
    expect(wrapper.text()).toContain('同批 2/3')
  })

  it('offers a continue action for a finished background task', async () => {
    const ButtonStub = {
      name: 'AButton',
      emits: ['click'],
      template: "<button @click=\"$emit('click')\"><slot /></button>",
    }
    const wrapper = mount(ChatTerminalCard, {
      props: {
        payload: payload({
          status: 'success',
          background: true,
          task_id: 'bg-9',
          output_preview: 'done',
          exit_code: 0,
          summary: '后台任务已完成',
        }),
        showStop: true,
      },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    // 终态后台卡默认收起，先展开才能看到「继续处理」按钮
    await wrapper.get('button.chat-card__head').trigger('click')
    await wrapper.get('[data-test="chat-terminal-continue"]').trigger('click')
    expect(String(wrapper.emitted('send')?.[0]?.[0] || '')).toContain('bg-9')
  })

})
