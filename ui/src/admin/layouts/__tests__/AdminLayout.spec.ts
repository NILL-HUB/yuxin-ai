import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, RouterLinkStub } from '@vue/test-utils'
import { nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import AdminLayout from '@/admin/layouts/AdminLayout.vue'
import { useAdminStore } from '@/shared/stores/admin'
import { setThemeForScope } from '@/shared/theme'

const mocks = vi.hoisted(() => ({
  adminChangePassword: vi.fn(),
  adminLogout: vi.fn(),
  routerReplace: vi.fn(),
}))

vi.mock('@/shared/services/admin-auth', () => ({
  adminChangePassword: mocks.adminChangePassword,
  adminLogout: mocks.adminLogout,
}))

vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>()
  return {
    // 其余导出（createRouter/createWebHashHistory 等）必须保留：AdminLayout 的
    // 依赖链会经 request.ts 加载 src/router/index.ts，缺导出会直接整套失败。
    ...actual,
    useRouter: () => ({
      replace: mocks.routerReplace,
    }),
    useRoute: () => ({ meta: {} }),
    RouterLink: RouterLinkStub,
    RouterView: { template: '<section data-test="router-view">管理内容</section>' },
  }
})

const buttonStub = {
  emits: ['click'],
  template: '<button type="button" @click="$emit(\'click\')"><slot /></button>',
}

const inputPasswordStub = {
  props: ['modelValue', 'placeholder'],
  emits: ['update:modelValue'],
  template: '<input type="password" :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" />',
}

const mountAdminLayout = () => mount(AdminLayout, {
  global: {
    stubs: {
      'a-button': buttonStub,
      'a-modal': { template: '<section><slot /></section>' },
      'a-form': { template: '<form><slot /></form>' },
      'a-form-item': { template: '<label><slot /></label>' },
      'a-input-password': inputPasswordStub,
      'router-link': RouterLinkStub,
      'router-view': { template: '<section data-test="router-view">管理内容</section>' },
    },
  },
})

describe('AdminLayout', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    useAdminStore().update({
      id: 'admin-1',
      username: 'admin',
      email: '',
      name: 'Root',
      avatar: '',
      status: 'active',
      roles: ['super_admin'],
      permissions: ['admin:access'],
    })
  })

  it('renders admin shell with account and router view', () => {
    const wrapper = mountAdminLayout()

    expect(wrapper.text()).toContain('钰见我Admin')
    expect(wrapper.text()).toContain('Root')
    expect(wrapper.find('[data-test="router-view"]').exists()).toBe(true)
  })

  it('switches admin theme without changing the user theme', async () => {
    localStorage.setItem('yujianwo-theme', 'barbie')
    const wrapper = mountAdminLayout()
    // 管理端侧边栏使用统一主题选择器（四套皮肤），而不是独立的亮暗按钮
    expect(wrapper.find('.tp-trigger').exists()).toBe(true)

    setThemeForScope('admin', 'barbie-dark', { syncRemote: false })
    await nextTick()

    expect(wrapper.classes()).toContain('admin-dark')
    expect(localStorage.getItem('yujianwo-admin-theme')).toBe('barbie-dark')
    // 用户端主题键保持原值，证明两端不再互相覆盖
    expect(localStorage.getItem('yujianwo-theme')).toBe('barbie')
  })

  it('logs out and redirects to admin login', async () => {
    mocks.adminLogout.mockResolvedValue({ data: {}, message: '退出登录成功' })
    const wrapper = mountAdminLayout()

    const logoutButton = wrapper.findAll('button').find((button) => button.text() === '退出')
    expect(logoutButton).toBeTruthy()

    await logoutButton!.trigger('click')

    expect(mocks.adminLogout).toHaveBeenCalled()
    expect(mocks.routerReplace).toHaveBeenCalledWith('/admin/login')
  })

  it('renders menu entries according to admin permissions', () => {
    useAdminStore().update({
      id: 'admin-2',
      username: 'viewer',
      email: 'viewer@example.com',
      name: 'Viewer',
      avatar: '',
      status: 'active',
      roles: ['viewer'],
      permissions: ['app:read', 'dataset:read', 'tool:read', 'mcp:read', 'skill:read', 'user:read', 'plan:read', 'redeem_code:read', 'audit_log:read'],
    })

    const wrapper = mountAdminLayout()

    expect(wrapper.text()).toContain('应用编排')
    expect(wrapper.text()).toContain('API工具管理')
    expect(wrapper.text()).toContain('MCP管理')
    expect(wrapper.text()).toContain('Skills管理')
    expect(wrapper.text()).toContain('用户管理')
    expect(wrapper.text()).toContain('套餐卡密')
    expect(wrapper.text()).toContain('审计日志')
    expect(wrapper.text()).not.toContain('工作流编排')
    expect(wrapper.text()).not.toContain('管理员')
    expect(wrapper.text()).not.toContain('角色权限')
    expect(wrapper.text()).not.toContain('系统知识库')
  })

  it('hides billing menu when redeem code read permission is missing', () => {
    useAdminStore().update({
      id: 'admin-3',
      username: 'planviewer',
      email: 'plan-viewer@example.com',
      name: 'Plan Viewer',
      avatar: '',
      status: 'active',
      roles: ['viewer'],
      permissions: ['plan:read'],
    })

    const wrapper = mountAdminLayout()

    expect(wrapper.text()).not.toContain('套餐卡密')
  })

  it('places feature flags under system config and removes the feature control group', () => {
    useAdminStore().update({
      id: 'admin-5',
      username: 'superadmin',
      email: '',
      name: 'Root',
      avatar: '',
      status: 'active',
      roles: ['super_admin'],
      permissions: ['admin:access', 'system_config:manage', 'orchestration_flag:read'],
    })

    const wrapper = mountAdminLayout()
    const groups = wrapper.findAll('.menu-group')
    const groupTitles = groups.map((group) => group.find('.group-header').text())

    expect(groupTitles.some((title) => title.includes('系统配置'))).toBe(true)
    expect(groupTitles.some((title) => title.includes('功能控制'))).toBe(false)

    const systemConfigGroup = groups.find((group) => group.find('.group-header').text().includes('系统配置'))!
    const itemLabels = systemConfigGroup.findAll('.menu-item').map((item) => item.text())
    expect(itemLabels).toContain('功能开关')
    const flagsItem = systemConfigGroup.findAll('.menu-item').find((item) => item.text().includes('功能开关'))
    expect(flagsItem).toBeTruthy()
  })

  it('shows the pool governance center with either read permission', () => {
    useAdminStore().update({
      id: 'admin-4',
      username: 'toolviewer',
      email: 'tool-viewer@example.com',
      name: 'Tool Viewer',
      avatar: '',
      status: 'active',
      roles: ['viewer'],
      permissions: ['tool_governance:read'],
    })

    expect(mountAdminLayout().text()).toContain('池治理中心')
  })

  it('hides the pool governance center without either read permission', () => {
    expect(mountAdminLayout().text()).not.toContain('池治理中心')
  })
})
