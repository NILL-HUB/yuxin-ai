import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import PoolGovernanceView from '@/admin/views/PoolGovernanceView.vue'
import { useAdminStore } from '@/shared/stores/admin'

const mocks = vi.hoisted(() => ({
  replace: vi.fn(),
  route: { query: { tab: 'definitions' } as Record<string, string> },
}))

vi.mock('vue-router', () => ({
  useRoute: () => mocks.route,
  useRouter: () => ({ replace: mocks.replace }),
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
  }),
}))

vi.mock('@/shared/components/GovernanceModeBanner.vue', () => ({
  default: { name: 'GovernanceModeBanner', template: '<div class="governance-banner" />' },
}))
vi.mock('@/admin/views/sub-pool-definition/index.vue', () => ({
  default: { name: 'SubPoolDefinitionView', template: '<div class="sub-pool-pane" />' },
}))
vi.mock('@/admin/views/AgentRoutingConfigView.vue', () => ({
  default: { name: 'AgentRoutingConfigView', template: '<div class="agent-routing-pane" />' },
}))
vi.mock('@/admin/views/ToolGovernanceView.vue', () => ({
  default: { name: 'ToolGovernanceView', template: '<div class="tool-governance-pane" />' },
}))

const tabsStub = {
  props: ['activeKey'],
  emits: ['change', 'update:activeKey'],
  template: `
    <div class="tabs-stub">
      <slot />
      <button class="switch-tools" type="button" @click="$emit('change', 'tools')">tools</button>
    </div>
  `,
}
const tabPaneStub = {
  props: ['title'],
  template: '<section class="tab-pane"><h3>{{ title }}</h3><slot /></section>',
}

const mountView = () =>
  mount(PoolGovernanceView, {
    global: {
      stubs: {
        'a-tabs': tabsStub,
        'a-tab-pane': tabPaneStub,
        'GovernanceModeBanner': true,
      },
    },
  })

const setPermissions = (permissions: string[]) => {
  useAdminStore().update({
    id: 'admin-1',
    username: 'admin',
    email: '',
    name: 'Root',
    avatar: '',
    status: 'active',
    roles: ['super_admin'],
    permissions,
  })
}

describe('PoolGovernanceView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mocks.route.query = { tab: 'definitions' }
  })

  it('renders definition and routing panes for agent pool readers', async () => {
    setPermissions(['agent_pool:read'])
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.find('.sub-pool-pane').exists()).toBe(true)
    expect(wrapper.find('.agent-routing-pane').exists()).toBe(true)
    expect(wrapper.find('.tool-governance-pane').exists()).toBe(false)
  })

  it('falls back to the tools pane when the requested tab is not permitted', async () => {
    mocks.route.query = { tab: 'definitions' }
    setPermissions(['tool_governance:read'])
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.find('.sub-pool-pane').exists()).toBe(false)
    expect(wrapper.find('.tool-governance-pane').exists()).toBe(true)
    expect(mocks.replace).toHaveBeenCalledWith({ query: { tab: 'tools' } })
  })

  it('writes the selected tab back to the route query', async () => {
    setPermissions(['agent_pool:read', 'tool_governance:read'])
    const wrapper = mountView()
    await flushPromises()

    await wrapper.find('.switch-tools').trigger('click')

    expect(mocks.replace).toHaveBeenCalledWith({ query: { tab: 'tools' } })
  })
})
