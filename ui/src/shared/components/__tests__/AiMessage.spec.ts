import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { QueueEvent } from '@/shared/config'

import AiMessage from '../AiMessage.vue'
import { workbenchState } from '@/shared/views/workbench'

// AiMessage 用 requestAnimationFrame 节流 markdown 渲染（SSE 流式优化）。
// jsdom 下 RAF 是异步的，测试同步查询会取到空列表，这里改为同步执行。
beforeEach(() => {
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
    cb(0)
    return 0
  })
  vi.stubGlobal('cancelAnimationFrame', () => {})
})

afterEach(() => {
  vi.unstubAllGlobals()
})

vi.mock('@/shared/hooks/use-audio', () => ({
  useAudioPlayer: () => ({
    messageAudioLoading: { value: false },
    thoughtAudioLoading: { value: false },
    isPlaying: { value: false },
    activeMessageId: { value: '' },
    activeThoughtId: { value: '' },
    activeStreamType: { value: '' },
    startAudioStream: vi.fn(),
    startTextAudioStream: vi.fn(),
    stopAudioStream: vi.fn(),
  }),
}))

vi.mock('@/shared/hooks/use-markdown-renderer', () => ({
  useMarkdownRenderer: () => ({
    renderMarkdown: (value: string) => value,
    renderMarkdownWithPlaceholder: (value: string) => value,
    handleMarkdownCopyClick: vi.fn(),
  }),
}))

describe('AiMessage.vue', () => {
  const mountAiMessage = (props: Record<string, unknown> = {}) =>
    mount(AiMessage, {
      props: {
        app: {
          name: '钰见我',
          avatar_text: '钰见我',
        },
        answer: '欢迎使用 钰见我',
        agent_thoughts: [],
        ...props,
      },
      global: {
        stubs: {
          AgentThought: true,
          DotFlashing: true,
          'a-image': {
            props: ['src', 'preview'],
            template: '<div class="image-stub" :data-src="src"></div>',
          },
          'a-avatar': {
            props: ['imageUrl', 'size', 'shape'],
            template: '<div class="avatar-stub" :data-image-url="imageUrl"><slot /></div>',
          },
          'a-space': { template: '<div><slot /></div>' },
          'a-divider': true,
          'icon-apps': true,
          'icon-check': true,
          'icon-clock-circle': true,
          'icon-copy': true,
          'icon-loading': true,
          'icon-pause': true,
          'icon-play-circle': true,
        },
      },
    })

  it('renders the 钰见我 full-text avatar when avatar_text is provided', () => {
    const wrapper = mountAiMessage()

    expect(wrapper.find('.avatar-stub').text()).toBe('钰见我')
    expect(wrapper.text()).toContain('钰见我')
    expect(wrapper.find('.avatar-stub').attributes('data-image-url')).toBeUndefined()
  })

  it('renders the answer as bubble-less markdown constrained by the chat column', () => {
    const wrapper = mountAiMessage({
      answer: '这是一段非常长的 AI 输出内容 '.repeat(20),
    })

    const root = wrapper.get('.group')
    const body = wrapper.get('.chat-ai-message__body')

    expect(root.classes()).toEqual(expect.arrayContaining(['max-w-full', 'min-w-0']))
    // 对齐 ZCode：助手回复无气泡（无玻璃/背景容器），只保留 markdown 正文层
    expect(body.classes()).toContain('markdown-content')
    expect(body.find('.markdown-body').exists()).toBe(true)
    expect(wrapper.find('.glass-message-bubble').exists()).toBe(false)
  })

  it('shows a lightweight loading row (no bubble) before the answer arrives', () => {
    const wrapper = mountAiMessage({
      answer: '',
      loading: true,
    })

    expect(wrapper.find('.chat-ai-message__loading').exists()).toBe(true)
    expect(wrapper.find('.glass-message-bubble').exists()).toBe(false)
  })

  it('renders the deep agent timeline when deep step thoughts exist', () => {
    const wrapper = mountAiMessage({
      show_technical_details: true,
      agent_thoughts: [
        {
          id: 'step-1',
          event: QueueEvent.deepStep,
          thought: '已规划任务：收集景点 / 规划行程',
          tool: 'todo',
          tool_input: {
            timeline: {
              step_type: 'plan',
              status: 'success',
              title: '拆解任务',
              detail: '已规划任务：收集景点 / 规划行程',
            },
          },
          latency: 1.8,
        },
      ],
    })

    expect(wrapper.find('.deep-agent-timeline').exists()).toBe(true)
    expect(wrapper.text()).toContain('拆解任务')
    expect(wrapper.text()).toContain('已规划任务：收集景点 / 规划行程')
  })

  it('renders image previews inside the deep agent timeline for image artifacts', () => {
    const wrapper = mountAiMessage({
      answer: '',
      answer_parts: [],
      show_technical_details: true,
      agent_thoughts: [
        {
          id: 'artifact-1',
          event: QueueEvent.deepArtifactCreated,
          thought: 'cover.png',
          tool: 'artifact',
          tool_input: {
            artifact: {
              name: 'cover.png',
              url: 'https://example.com/cover.png',
              extension: 'png',
              mime_type: 'image/png',
            },
          },
        },
      ],
    })

    expect(wrapper.find('.deep-agent-timeline').exists()).toBe(true)
    expect(wrapper.find('.chat-image-gallery').exists()).toBe(true)
    expect(wrapper.find('.image-stub').attributes('data-src')).toBe('https://example.com/cover.png')
    expect(wrapper.text()).toContain('生成图片')
    expect(wrapper.text()).toContain('png · image/png')
  })

  it('falls back to the legacy deep thinking panel when only deep_thinking exists', () => {
    const wrapper = mountAiMessage({
      show_technical_details: true,
      agent_thoughts: [
        {
          id: 'deep-1',
          event: QueueEvent.deepThinking,
          thought: '先分析约束，再拆解步骤',
          latency: 1.8,
        },
      ],
    })

    expect(wrapper.find('.deep-thinking-panel').exists()).toBe(true)
    expect(wrapper.text()).toContain('先分析约束，再拆解步骤')
  })

  it('hides technical details and metrics by default on user-facing surfaces', () => {
    const wrapper = mountAiMessage({
      latency: 1.8,
      // 2026-10-07 起消息底部展示「本次消耗算力值」（credits），旧的 X Tokens 已下线
      credits: 123,
      agent_thoughts: [
        {
          id: 'step-1',
          event: QueueEvent.deepStep,
          thought: '内部推理步骤',
          tool: 'todo',
          tool_input: {
            timeline: {
              step_type: 'plan',
              status: 'success',
              title: '拆解任务',
              detail: '内部推理步骤',
            },
          },
        },
      ],
    })

    // 用户面默认不渲染技术细节（CoT / 深度轨迹），但保留耗时与算力元信息（ZCode 同款小字行）
    expect(wrapper.find('.deep-agent-timeline').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('拆解任务')
    expect(wrapper.text()).toContain('123')
    expect(wrapper.text()).toContain('1秒')
  })

  it('shows a live elapsed timer while the round is running, then the authoritative latency once it completes', async () => {
    vi.useFakeTimers()
    try {
      const wrapper = mountAiMessage({
        answer: '',
        latency: 0,
        loading: true,
      })

      // 从需求发出即开始走表（任务卡住时用户能看到 Agent 已工作多久）
      expect(wrapper.text()).toContain('0秒')

      await vi.advanceTimersByTimeAsync(3000)
      await nextTick()
      expect(wrapper.text()).toContain('3秒')

      // 完成后切换为服务端权威总耗时，秒表停走且不再显示
      await wrapper.setProps({ loading: false, latency: 8.4 })
      expect(wrapper.text()).toContain('8秒')
      expect(wrapper.text()).not.toContain('3秒')

      await vi.advanceTimersByTimeAsync(2000)
      await nextTick()
      expect(wrapper.text()).toContain('8秒')
      expect(wrapper.text()).not.toContain('5秒')
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows technical details when the admin surface opts in', () => {
    const wrapper = mountAiMessage({
      latency: 1.8,
      credits: 123,
      show_technical_details: true,
      agent_thoughts: [
        {
          id: 'step-1',
          event: QueueEvent.deepStep,
          thought: '内部推理步骤',
          tool: 'todo',
          tool_input: {
            timeline: {
              step_type: 'plan',
              status: 'success',
              title: '拆解任务',
              detail: '内部推理步骤',
            },
          },
        },
      ],
    })

    expect(wrapper.find('.deep-agent-timeline').exists()).toBe(true)
    expect(wrapper.text()).toContain('123')
    expect(wrapper.text()).toContain('1秒')
  })

  it('renders the work log for agent_progress events', () => {
    const wrapper = mountAiMessage({
      answer: '',
      loading: true,
      agent_thoughts: [
        {
          id: 'progress-1',
          position: 1,
          event: QueueEvent.agentProgress,
          tool: 'search_knowledge_base',
          tool_input: {
            progress: {
              stage: 'tool',
              status: 'running',
              event_id: 'progress-1',
              row_id: 'progress-1',
              row_kind: 'tool',
              tool_label: '知识库检索',
            },
          },
        },
      ],
    })

    expect(wrapper.find('[data-test="chat-worklog"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="chat-progress-cards"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('知识库检索')
  })

  it('renders image and artifact parts from the unified multimodal output protocol', async () => {
    const wrapper = mountAiMessage({
      answer: '已生成图片与附件',
      answer_parts: [
        { type: 'text', text: '已生成图片与附件' },
        { type: 'image', url: 'https://example.com/cover.png', name: 'cover.png' },
        { type: 'image', url: 'https://example.com/detail.png', name: 'detail.png' },
        { type: 'artifact', url: 'https://example.com/plan.docx', name: 'plan.docx', extension: 'docx' },
      ],
    })

    expect(wrapper.find('.chat-image-gallery').exists()).toBe(true)
    expect(wrapper.find('.image-stub').attributes('data-src')).toBe('https://example.com/cover.png')
    expect(wrapper.findAll('.chat-image-gallery__thumb')).toHaveLength(2)
    expect(wrapper.text()).toContain('1/2')

    await wrapper.findAll('.chat-image-gallery__thumb')[1].trigger('click')

    expect(wrapper.find('.image-stub').attributes('data-src')).toBe('https://example.com/detail.png')
    expect(wrapper.find('.message-artifact-card').exists()).toBe(true)
    expect(wrapper.text()).toContain('plan.docx')
    expect(wrapper.text()).toContain('下载附件')
  })

  it('opens the file workbench from the artifact card preview action', async () => {
    const wrapper = mountAiMessage({
      answer: '已生成附件',
      answer_parts: [
        { type: 'artifact', url: 'https://example.com/plan.docx', name: 'plan.docx', extension: 'docx' },
      ],
    })

    const previewButton = wrapper.get('button.message-artifact-card__link')
    expect(previewButton.text()).toContain('预览')

    await previewButton.trigger('click')

    expect(workbenchState.open).toBe(true)
    expect(workbenchState.stack[workbenchState.stack.length - 1]).toMatchObject({
      type: 'file',
      url: 'https://example.com/plan.docx',
      name: 'plan.docx',
      extension: 'docx',
    })

    // 单例状态复位，避免污染后续用例
    workbenchState.open = false
    workbenchState.stack = []
  })

  it('hands artifact preview to the caller when an override is provided', async () => {
    const onPreview = vi.fn()
    const wrapper = mountAiMessage({
      answer: '已生成附件',
      answer_parts: [
        { type: 'artifact', url: 'https://example.com/plan.docx', name: 'plan.docx', extension: 'docx' },
      ],
      artifact_preview: onPreview,
    })

    await wrapper.get('button.message-artifact-card__link').trigger('click')

    expect(onPreview).toHaveBeenCalledWith({
      name: 'plan.docx',
      url: 'https://example.com/plan.docx',
      extension: 'docx',
    })
    // 移动端接管后不再打开桌面工作台
    expect(workbenchState.open).toBe(false)
  })

  it('does not render unsafe artifact urls as clickable links', async () => {
    const wrapper = mountAiMessage({
      answer: '已生成附件',
      answer_parts: [
        {
          type: 'artifact',
          url: 'javascript:alert(document.cookie)',
          name: 'evil.html',
          extension: 'html',
        },
      ],
    })

    const card = wrapper.get('.message-artifact-card')
    expect(card.text()).toContain('evil.html')
    // 危险协议不得进入 href，也不给「预览」入口
    expect(card.findAll('a')).toHaveLength(0)
    expect(card.find('button.message-artifact-card__link').exists()).toBe(false)
    expect(wrapper.html()).not.toContain('href="javascript')
  })

  it('renders one unified gallery for images from different groups', async () => {
    const wrapper = mountAiMessage({
      answer: '已生成两组穿搭图',
      answer_parts: [
        { type: 'text', text: '已生成两组穿搭图' },
        { type: 'image', url: 'https://example.com/1.png', name: 'look-1.png', group_id: 'batch-a', group_name: '通勤穿搭' },
        { type: 'image', url: 'https://example.com/2.png', name: 'look-2.png', group_id: 'batch-a', group_name: '通勤穿搭' },
        { type: 'image', url: 'https://example.com/3.png', name: 'look-3.png', group_id: 'batch-b', group_name: '雨天穿搭' },
      ],
    })

    const galleries = wrapper.findAll('.chat-image-gallery')
    expect(galleries).toHaveLength(1)
    expect(galleries[0].text()).toContain('1/3')
    expect(wrapper.findAll('.chat-image-gallery__thumb')).toHaveLength(3)

    await wrapper.findAll('.chat-image-gallery__thumb')[2].trigger('click')

    expect(wrapper.find('.image-stub').attributes('data-src')).toBe('https://example.com/3.png')
  })
})
