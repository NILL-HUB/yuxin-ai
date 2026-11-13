import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  push: vi.fn(),
  current: { fullPath: '/', path: '/' },
}))

vi.mock('@/router', () => ({
  default: {
    currentRoute: { value: mocks.current },
    push: mocks.push,
  },
}))

import { redirectToLogin } from '../login-redirect'

describe('redirectToLogin realm 分流', () => {
  beforeEach(() => {
    mocks.push.mockReset()
    mocks.current.fullPath = '/'
    mocks.current.path = '/'
  })

  it('管理端请求 401：即便当前路由仍是 /，也回管理端登录页并提示失效', () => {
    redirectToLogin('/', 'admin')
    expect(mocks.push).toHaveBeenCalledWith({
      path: '/admin/login',
      query: { reason: 'expired' },
    })
  })

  it('管理端路径携带原路径回跳', () => {
    redirectToLogin('/admin/apps?page=2', 'admin')
    expect(mocks.push).toHaveBeenCalledWith({
      path: '/admin/login',
      query: { redirect: '/admin/apps?page=2', reason: 'expired' },
    })
  })

  it('移动管理端回 /admin/m/login', () => {
    redirectToLogin('/admin/m/overview', 'admin')
    expect(mocks.push).toHaveBeenCalledWith({
      path: '/admin/m/login',
      query: { redirect: '/admin/m/overview', reason: 'expired' },
    })
  })

  it('已在管理端登录页时不重复跳转', () => {
    mocks.current.fullPath = '/admin/login'
    mocks.current.path = '/admin/login'
    redirectToLogin('/admin/login', 'admin')
    expect(mocks.push).not.toHaveBeenCalled()
  })

  it('用户端 401 仍回用户登录页', () => {
    mocks.current.fullPath = '/home'
    mocks.current.path = '/home'
    redirectToLogin('/home', 'user')
    expect(mocks.push).toHaveBeenCalledWith({
      path: '/auth/login',
      query: { redirect: '/home' },
    })
  })
})
