/**
 * 失败提示条：展示服务端可读原因，提供「继续执行 / 忽略」。
 *
 * 注意：这里是「用户可见的失败交接」，不是技术错误卡——文案必须能指导下一步。
 */
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import RunFailureBanner from '../RunFailureBanner.vue'

describe('RunFailureBanner', () => {
  it('renders the failure hint and emits resume', async () => {
    const wrapper = mount(RunFailureBanner, {
      props: { hint: '网络连接出现波动，已尝试自动恢复' },
    })

    expect(wrapper.text()).toContain('任务中断')
    expect(wrapper.text()).toContain('网络连接出现波动')

    await wrapper.get('[data-test="resume-failure"]').trigger('click')
    expect(wrapper.emitted('resume')).toEqual([[]])
  })

  it('emits dismiss without resuming', async () => {
    const wrapper = mount(RunFailureBanner, { props: { hint: '执行超时' } })

    await wrapper.get('[data-test="dismiss-failure"]').trigger('click')

    expect(wrapper.emitted('dismiss')).toEqual([[]])
    expect(wrapper.emitted('resume')).toBeUndefined()
  })
})
