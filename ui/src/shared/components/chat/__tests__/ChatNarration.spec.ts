import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import ChatNarration from '@/shared/components/chat/ChatNarration.vue'
import type { ProgressEntry } from '@/shared/views/chat-progress'
import type { TaskProgressPayload } from '@/shared/views/chat-stream'

const entry = (
  narration: NonNullable<TaskProgressPayload['narration']>,
  position = 0,
): ProgressEntry => ({
  key: `k-${position}`,
  position,
  payload: {
    stage: String(narration.kind || 'thought'),
    status: String(narration.status || 'success'),
    event_id: `e-${position}`,
    narration,
  } as ProgressEntry['payload'],
})

describe('ChatNarration', () => {
  it('renders first-person thought, memory, plan and tool lines', () => {
    const wrapper = mount(ChatNarration, {
      props: {
        entries: [
          entry({ kind: 'thought', status: 'success', text: '先确认一下你的偏好' }, 0),
          entry(
            { kind: 'memory', status: 'success', memory_items: ['偏好用终端和搜索'] },
            1,
          ),
          entry({ kind: 'plan', status: 'success', steps: ['查资料', '整理结果'] }, 2),
          entry(
            { kind: 'tool', status: 'success', tool_label: '联网搜索', summary: '找到 3 条结果' },
            3,
          ),
        ],
      },
    })

    expect(wrapper.find('[data-test="chat-narration"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('翻了翻之前的记录')
    // 2026-12-04 审计：组件一直在传 count，但 i18n 模板缺占位符，条数被 i18n 静默丢弃。
    // 模板补上 {count} 后，这里必须能读到条数，否则「回忆起几条」对用户仍不可见。
    expect(wrapper.text()).toContain('1 条')
    // 2026-11-15：计划不再有「我打算分 N 步来做」引导句——步骤自己说话
    expect(wrapper.text()).toContain('查资料')
    expect(wrapper.text()).toContain('找到 3 条结果')
    // 2026-11-15：标签词从系统术语改为动作词（思考→思路、记忆→回忆、汇报→完成）
    expect(wrapper.text()).toContain('思路')
    expect(wrapper.text()).toContain('回忆')
    expect(wrapper.text()).toContain('完成')
  })

  it('merges consecutive tools without summary into one readable line', () => {
    // 2026-11-15 NILL 实测：一次闲聊触发 Screenshot / 本机终端 / Snapshot，
    // 过程区刷出多个一模一样的「完成」，看不出发生了什么。
    const wrapper = mount(ChatNarration, {
      props: {
        entries: [
          entry({ kind: 'tool', status: 'success', tool_label: 'Screenshot' }, 0),
          entry({ kind: 'tool', status: 'success', tool_label: '本机终端' }, 1),
          entry({ kind: 'tool', status: 'success', tool_label: 'Snapshot' }, 2),
        ],
      },
    })

    expect(wrapper.findAll('.chat-narration__line')).toHaveLength(1)
    const text = wrapper.text()
    expect(text).toContain('Screenshot')
    expect(text).toContain('本机终端')
    expect(text).toContain('Snapshot')
    expect(text).toContain('都跑完了')
  })

  it('keeps a tool with summary as its own line', () => {
    const wrapper = mount(ChatNarration, {
      props: {
        entries: [
          entry({ kind: 'tool', status: 'success', tool_label: '联网搜索', summary: '找到 3 条结果' }, 0),
          entry({ kind: 'tool', status: 'success', tool_label: 'Snapshot' }, 1),
        ],
      },
    })

    expect(wrapper.findAll('.chat-narration__line')).toHaveLength(2)
    expect(wrapper.text()).toContain('找到 3 条结果')
    expect(wrapper.text()).toContain('Snapshot')
  })

  it('renders tool and memory confirmation asks as narration beats', () => {    const wrapper = mount(ChatNarration, {
      props: {
        entries: [
          entry({ kind: 'ask', status: 'pending', ask_kind: 'tool' }, 0),
          entry({ kind: 'ask', status: 'pending', ask_kind: 'memory', count: 2 }, 1),
        ],
      },
    })
    expect(wrapper.text()).toContain('需要你确认')
    expect(wrapper.text()).toContain('读取这 2 条机密记忆')
    expect(wrapper.text()).toContain('确认')
  })

  it('shows the latest lines and can expand the full process', async () => {
    const entries = Array.from({ length: 7 }, (_, index) =>
      entry({ kind: 'thought', status: 'success', text: `第 ${index + 1} 步` }, index),
    )
    const wrapper = mount(ChatNarration, { props: { entries } })

    expect(wrapper.findAll('.chat-narration__line')).toHaveLength(4)
    expect(wrapper.text()).not.toContain('第 1 步')
    const toggle = wrapper.get('.chat-narration__toggle')
    await toggle.trigger('click')
    expect(wrapper.findAll('.chat-narration__line')).toHaveLength(7)
    expect(wrapper.text()).toContain('第 1 步')
  })

  it('renders nothing without narration facts', () => {
    const wrapper = mount(ChatNarration, {
      props: {
        entries: [
          {
            key: 'legacy',
            position: 0,
            payload: { stage: 'tool', status: 'success', event_id: 'legacy' } as ProgressEntry['payload'],
          },
        ],
      },
    })
    expect(wrapper.find('[data-test="chat-narration"]').exists()).toBe(false)
  })

  it('renders model thought as markdown and keeps clarify terse', () => {
    const wrapper = mount(ChatNarration, {
      props: {
        entries: [
          entry(
            {
              kind: 'thought',
              status: 'success',
              text: '先看 **重点**\n\n- 第一步\n- 第二步',
            },
            0,
          ),
          entry(
            {
              kind: 'ask',
              status: 'pending',
              ask_kind: 'clarify',
              question: '请确认：\n\n- A 方案\n- B 方案',
            },
            1,
          ),
        ],
      },
    })

    // 只有思考是 Markdown；追问只报一句「需要你确认一下」，
    // 不复述问题全文（正文/追问卡片已经展示过，重复贴一遍读起来像复读机）
    const markdownLines = wrapper.findAll('.markdown-body')
    expect(markdownLines).toHaveLength(1)
    expect(wrapper.find('strong').text()).toBe('重点')
    // 列表没有被当成纯文本塌陷
    expect(wrapper.findAll('.markdown-body li')).toHaveLength(2)
    expect(wrapper.text()).not.toContain('**重点**')
    expect(wrapper.text()).toContain('需要你确认一下')
    expect(wrapper.text()).not.toContain('A 方案')
    // 2026-11-15：思考不再有「我想了一下：」前缀，模型文本直接呈现
    expect(wrapper.text()).toContain('先看')
  })

  it('parses a leading list in model text after splitting off the template prefix', () => {
    const wrapper = mount(ChatNarration, {
      props: {
        entries: [
          entry({ kind: 'thought', status: 'success', text: '- 第一步\n- 第二步' }, 0),
        ],
      },
    })

    // 前缀已置空（去掉客服句式）；这行留作回归守卫：一旦又加回『我…：』
    // 这类模板前缀，此断言会红。
    // 2026-11-15：前缀已置空（去掉客服句式），因此**不再渲染 prefix 元素**；
    // 模型文本整段进 markdown，首行 `- 第一步` 正常解析为列表项。
    expect(wrapper.find('.chat-narration__prefix').exists()).toBe(false)
    const markdown = wrapper.get('.markdown-body')
    expect(markdown.findAll('li')).toHaveLength(2)
    expect(markdown.text()).not.toContain('我想了一下')
    expect(markdown.text()).not.toContain('- 第一步')
  })

  it('splits tool summary prefixes only when the summary starts with a block marker', () => {
    const wrapper = mount(ChatNarration, {
      props: {
        entries: [
          entry(
            { kind: 'tool', status: 'success', tool_label: '联网搜索', summary: '- 结果一\n- 结果二' },
            0,
          ),
          entry(
            { kind: 'tool', status: 'success', tool_label: '联网搜索', summary: '找到 3 条结果' },
            1,
          ),
        ],
      },
    })

    // 2026-11-15：`toolSuccess` 不再加「{tool}，」前缀（改成只报摘要），
    // 因此列表摘要直接以 markdown 渲染，普通散文就是一句结果。
    expect(wrapper.findAll('.markdown-body li')).toHaveLength(2)
    expect(wrapper.text()).toContain('找到 3 条结果')
    expect(wrapper.text()).not.toContain('联网搜索，找到')
  })

  it('keeps template-composed memory lines as plain text', () => {
    const wrapper = mount(ChatNarration, {
      props: {
        entries: [
          entry(
            { kind: 'memory', status: 'success', memory_items: ['**原样**记忆'] },
            0,
          ),
        ],
      },
    })

    expect(wrapper.find('.markdown-body').exists()).toBe(false)
    expect(wrapper.get('.plain-text-block').text()).toContain('翻了翻之前的记录')
    expect(wrapper.find('strong').exists()).toBe(false)
  })

  it('hides empty thought templates instead of showing robotic stock lines', () => {
    const wrapper = mount(ChatNarration, {
      props: {
        entries: [
          entry({ kind: 'thought', status: 'success', text: '' }, 0),
          entry({ kind: 'thought', status: 'running', text: '   ' }, 1),
        ],
      },
    })

    expect(wrapper.find('[data-test="chat-narration"]').exists()).toBe(false)
  })

  it('renders async summary as a plain progress line without the thought prefix', () => {
    const wrapper = mount(ChatNarration, {
      props: {
        entries: [
          entry(
            {
              kind: 'thought',
              status: 'success',
              text: '我在文件中心找到了 6 份结果，正在核对是哪一份。',
              source: 'async_summary',
            },
            0,
          ),
        ],
      },
    })

    const text = wrapper.text()
    expect(text).toContain('我在文件中心找到了 6 份结果')
    expect(text).not.toContain('我想了一下')
    expect(text).toContain('进展')
  })
})

