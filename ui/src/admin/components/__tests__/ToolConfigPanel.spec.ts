/**
 * 工具计费开关（2026-12-14）：
 * - 公共 AI 配置只做模型绑定；工具计费开关唯一入口在本页「凭证与计费」；
 * - 4 类开关（内置 / MCP / 技能 / API）读写同一套接口，不出现第二套实现。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent } from 'vue'

import ToolConfigPanel from '../ToolConfigPanel.vue'

const mocks = vi.hoisted(() => ({
  listToolBillingSwitches: vi.fn(),
  updatePublicAIFeature: vi.fn(),
  listBuiltin: vi.fn(),
}))

vi.mock('@/shared/services/admin-tools', () => ({
  listBuiltinToolCredentialProviders: mocks.listBuiltin,
  updateBuiltinToolCredential: vi.fn(),
}))

vi.mock('@/admin/services/admin-public-ai-feature', () => ({
  listToolBillingSwitches: mocks.listToolBillingSwitches,
  updatePublicAIFeature: mocks.updatePublicAIFeature,
}))

const slotStub = { template: '<div><slot /></div>' }
const SwitchStub = defineComponent({
  props: { modelValue: { type: Boolean, default: false }, loading: Boolean },
  emits: ['change'],
  template:
    '<button class="switch-stub" @click="$emit(\'change\', !modelValue)">{{ modelValue }}</button>',
})

const render = async () => {
  mocks.listBuiltin.mockResolvedValue({ data: { list: [] } })
  mocks.listToolBillingSwitches.mockResolvedValue({
    items: [
      { feature_key: 'builtin_tool', billable: true },
      { feature_key: 'mcp_tool', billable: true },
      { feature_key: 'skill_run', billable: true },
      { feature_key: 'api_tool', billable: false },
    ],
    total: 4,
  })
  mocks.updatePublicAIFeature.mockResolvedValue({})
  const wrapper = mount(ToolConfigPanel, {
    global: {
      stubs: {
        AppCard: slotStub,
        AppButton: slotStub,
        AppEmpty: slotStub,
        ApiToolCredentialPanel: true,
        ToolBillingPanel: true,
        CredentialFieldRow: true,
        'a-switch': SwitchStub,
        'a-spin': slotStub,
        'a-dropdown': slotStub,
        'a-tooltip': slotStub,
      },
    },
  })
  await flushPromises()
  return wrapper
}

describe('ToolConfigPanel billing switches', () => {
  beforeEach(() => vi.clearAllMocks())

  it('renders all four billing switches from the dedicated endpoint', async () => {
    const wrapper = await render()

    // 切到计费分段
    const billingTab = wrapper.findAll('button').find((b) => b.text() === '计费')
    expect(billingTab).toBeTruthy()
    await billingTab!.trigger('click')
    await flushPromises()

    expect(wrapper.findAll('.cp-billable__row')).toHaveLength(4)
    expect(wrapper.text()).toContain('内置工具')
    expect(wrapper.text()).toContain('MCP 工具')
    expect(wrapper.text()).toContain('技能 / CLI 执行')
    expect(wrapper.text()).toContain('API 工具 / 联网搜索')
  })

  it('writes billable through the shared public-ai update entry', async () => {
    const wrapper = await render()
    const billingTab = wrapper.findAll('button').find((b) => b.text() === '计费')
    await billingTab!.trigger('click')
    await flushPromises()

    const firstSwitch = wrapper.findAll('.switch-stub')[0]
    await firstSwitch.trigger('click')
    await flushPromises()

    expect(mocks.updatePublicAIFeature).toHaveBeenCalledWith('builtin_tool', {
      billable: false,
    })
  })
})
