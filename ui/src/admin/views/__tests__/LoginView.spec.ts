import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import AdminLoginView from '@/admin/views/LoginView.vue'

const mocks = vi.hoisted(() => ({
  adminLogin: vi.fn(),
  routerReplace: vi.fn(),
  messageError: vi.fn(),
  messageWarning: vi.fn(),
  routeQuery: {} as Record<string, string>,
}))

vi.mock('@/shared/services/admin-auth', () => ({
  adminLogin: mocks.adminLogin,
}))

vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>()
  return {
    // 保留 createRouter 等真实导出：组件依赖链会经 request.ts 加载
    // src/router/index.ts，只 mock 两个 hook 会让整套导入直接抛错。
    ...actual,
    useRouter: () => ({
      replace: mocks.routerReplace,
    }),
    useRoute: () => ({
      query: mocks.routeQuery,
    }),
  }
})

vi.mock('@arco-design/web-vue', () => ({
  Message: {
    error: mocks.messageError,
    warning: mocks.messageWarning,
  },
}))

HTMLCanvasElement.prototype.getContext = vi.fn(() => null) as never

const renderView = () => {
  return mount(AdminLoginView, {
    attachTo: document.body,
    global: {
      stubs: {
        AdminLoginBackground: {
          name: 'AdminLoginBackground',
          template: '<div class="admin-login-background-stub" />',
        },
        IconYujianwo: true,
        'icon-user': true,
        'icon-lock': true,
        'icon-eye': true,
        'icon-eye-invisible': true,
        'icon-close-circle-fill': true,
      },
    },
  })
}

const submitForm = async (wrapper: ReturnType<typeof renderView>) => {
  const form = wrapper.find('form')
  await form.trigger('submit')
  await flushPromises()
}

describe('AdminLoginView', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    mocks.routeQuery = {}
  })

  it('renders redesigned admin login layout', () => {
    const wrapper = renderView()

    expect(wrapper.text()).toContain('管理控制台')
    expect(wrapper.text()).toContain('独立凭证')
    expect(wrapper.text()).toContain('权限审计')
    expect(wrapper.find('input[placeholder="输入管理员账号或邮箱"]').exists()).toBe(true)
    expect(wrapper.find('input[placeholder="输入管理员密码"]').exists()).toBe(true)
    expect(wrapper.find('.admin-login-background-stub').exists()).toBe(true)
  })

  it('disables submit button when fields are empty', () => {
    const wrapper = renderView()

    expect(wrapper.find('button.submit-btn').attributes('disabled')).toBeDefined()
  })

  it('validates required fields before login', async () => {
    const wrapper = renderView()

    await submitForm(wrapper)

    expect(mocks.adminLogin).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('请输入管理员账号或邮箱和密码')
  })

  it('logs in and redirects to admin dashboard', async () => {
    mocks.adminLogin.mockResolvedValue({ data: { access_token: 'admin-token' } })
    const wrapper = renderView()

    await wrapper.find('input[placeholder="输入管理员账号或邮箱"]').setValue('admin')
    await wrapper.find('input[placeholder="输入管理员密码"]').setValue('Root123456')
    await submitForm(wrapper)

    expect(mocks.adminLogin).toHaveBeenCalledWith('admin', 'Root123456')
    expect(mocks.routerReplace).toHaveBeenCalledWith('/admin')
  })

  it('shows friendly message when login fails', async () => {
    mocks.adminLogin.mockRejectedValue(new Error('账号不存在或者密码错误'))
    const wrapper = renderView()

    await wrapper.find('input[placeholder="输入管理员账号或邮箱"]').setValue('admin')
    await wrapper.find('input[placeholder="输入管理员密码"]').setValue('Wrong123456')
    await submitForm(wrapper)

    expect(mocks.messageError).toHaveBeenCalled()
  })

  it('prompts session expired and returns to redirect target after login', async () => {
    mocks.routeQuery = { reason: 'expired', redirect: '/admin/apps' }
    mocks.adminLogin.mockResolvedValue({ data: { access_token: 'admin-token' } })
    const wrapper = renderView()

    expect(mocks.messageWarning).toHaveBeenCalledWith('登录已失效，请重新登录管理后台')

    await wrapper.find('input[placeholder="输入管理员账号或邮箱"]').setValue('admin')
    await wrapper.find('input[placeholder="输入管理员密码"]').setValue('Root123456')
    await submitForm(wrapper)

    expect(mocks.routerReplace).toHaveBeenCalledWith('/admin/apps')
  })

  it('remembers identifier when remember is checked', async () => {
    mocks.adminLogin.mockResolvedValue({ data: { access_token: 'admin-token' } })
    const wrapper = renderView()

    await wrapper.find('input[placeholder="输入管理员账号或邮箱"]').setValue('admin')
    await wrapper.find('input[placeholder="输入管理员密码"]').setValue('Root123456')
    await wrapper.find('input[type="checkbox"]').setValue(true)
    await submitForm(wrapper)

    expect(localStorage.getItem('admin_remember_identifier')).toBe('admin')
  })
})
