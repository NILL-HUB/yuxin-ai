import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ChatAgentCard from '@/shared/components/chat/ChatAgentCard.vue'
import type { ChatAgentCardData } from '@/shared/views/chat-progress'

const card = (overrides: Partial<ChatAgentCardData> = {}): ChatAgentCardData => ({
  id: 'agent-1',
  name: '资料整理助手',
  status: 'running',
  text: '',
  details: [],
  ...overrides,
})

describe('ChatAgentCard', () => {
  it('renders sub-agent result text as markdown without collapsing line breaks', () => {
    const wrapper = mount(ChatAgentCard, {
      props: {
        card: card({
          text: '已整理完成：\n第一行结果\n第二行结果\n\n- 要点一\n- 要点二',
        }),
      },
    })

    const body = wrapper.get('[data-test="chat-agent-card-text"]')
    expect(body.classes()).toContain('markdown-content--compact')
    // breaks:true → 单换行输出 <br>，多行不会塌成一行
    expect(body.get('.markdown-body').html()).toContain('<br>')
    expect(body.findAll('li')).toHaveLength(2)
    expect(body.text()).toContain('要点一')

    wrapper.unmount()
  })

  it('keeps the card title and summary as plain single-line text', () => {
    const wrapper = mount(ChatAgentCard, {
      props: { card: card({ text: '结果' }) },
    })

    const title = wrapper.get('.chat-card__title')
    const summary = wrapper.get('.chat-card__summary')
    expect(title.text()).toBe('资料整理助手')
    expect(summary.find('.markdown-body').exists()).toBe(false)

    wrapper.unmount()
  })

  it('shows a cancelled terminal state instead of staying on waiting', () => {
    // 未执行就结束（用户取消）时，卡片必须收敛到「已取消」，不能停在「等待中」。
    const wrapper = mount(ChatAgentCard, {
      props: { card: card({ status: 'cancelled' }) },
    })

    expect(wrapper.get('.chat-card__summary').text()).toContain('已取消')

    wrapper.unmount()
  })
})
