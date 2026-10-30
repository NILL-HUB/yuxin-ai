import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ToolConfirmationCard from '../ToolConfirmationCard.vue'
import type { ToolConfirmationPrompt } from '@/shared/models/tool-confirmation'

const prompt: ToolConfirmationPrompt = {
  id: 'confirm-1',
  tool_name: 'delete_user',
  risk_level: 'high',
  spent_credits: 12,
  tool_input: { user_id: 'u1' },
}

describe('ToolConfirmationCard.vue', () => {
  it('should render a human summary and hide technical fields by default', async () => {
    const wrapper = mount(ToolConfirmationCard, {
      props: { prompt },
    })

    expect(wrapper.text()).toContain('高风险')
    // 历史 UI 在确认卡上展示「N 算力值」；该值确认前恒为 0、确认后也无实际记录，
    // 只会误导用户，已移除（2026-10-30）。
    expect(wrapper.text()).not.toContain('算力值')
    expect(wrapper.text()).not.toContain('12')
    expect(wrapper.text()).toContain('这一步需要你确认后')
    expect(wrapper.text()).not.toContain('high')

    // 技术字段保留在折叠区：默认 closed，用户主动展开才看到
    const details = wrapper.get('details.aicss-tool-confirm__details')
    expect((details.element as HTMLDetailsElement).open).toBe(false)
    expect(details.text()).toContain('delete_user')
    expect(details.text()).toContain('user_id')
  })

  it('should emit confirm event', async () => {
    const wrapper = mount(ToolConfirmationCard, {
      props: { prompt },
    })

    await wrapper.get('[data-test="tool-confirm"]').trigger('click')

    expect(wrapper.emitted('confirm')?.[0]).toEqual([prompt.id, false])
  })

  it('should emit cancel event', async () => {
    const wrapper = mount(ToolConfirmationCard, {
      props: { prompt },
    })

    await wrapper.get('[data-test="tool-cancel"]').trigger('click')

    expect(wrapper.emitted('cancel')?.[0]).toEqual([prompt.id])
  })
})

describe('ToolConfirmationCard remember grant', () => {
  it('renders the checkbox only when the backend allows a persistent grant', () => {
    const grantable = mount(ToolConfirmationCard, {
      props: { prompt: { ...prompt, grantable: true } },
    })
    expect(grantable.find('[data-test="tool-remember-grant"]').exists()).toBe(true)

    const locked = mount(ToolConfirmationCard, {
      props: { prompt: { ...prompt, grantable: false } },
    })
    expect(locked.find('[data-test="tool-remember-grant"]').exists()).toBe(false)
  })

  it('passes remember=true to confirm when checked', async () => {
    const wrapper = mount(ToolConfirmationCard, {
      props: { prompt: { ...prompt, grantable: true } },
    })
    await wrapper.get('[data-test="tool-remember-grant"]').setValue(true)
    await wrapper.get('[data-test="tool-confirm"]').trigger('click')

    expect(wrapper.emitted('confirm')?.[0]).toEqual([prompt.id, true])
  })
})


describe('ToolConfirmationCard risk label', () => {
  it('renders medium risk as 中风险, not the default 高风险', () => {
    const wrapper = mount(ToolConfirmationCard, {
      props: { prompt: { ...prompt, risk_level: 'medium' } },
    })
    expect(wrapper.text()).toContain('中等风险')
    expect(wrapper.text()).not.toContain('高风险')
  })
})
