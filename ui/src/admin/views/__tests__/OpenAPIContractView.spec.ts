import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import OpenAPIContractView from '@/admin/views/OpenAPIContractView.vue'

const mocks = vi.hoisted(() => ({
  getAdminOpenAPIContract: vi.fn(),
}))

vi.mock('@/admin/services/openapi-contract', () => ({
  getAdminOpenAPIContract: mocks.getAdminOpenAPIContract,
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
  }),
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: { error: vi.fn(), success: vi.fn(), warning: vi.fn() },
}))

function mountView() {
  return mount(OpenAPIContractView, {
    global: {
      stubs: {
        'a-input': true,
        'a-select': true,
        'a-table': true,
        'a-table-column': true,
        'a-drawer': true,
        'a-button': true,
        'a-tag': true,
      },
    },
  })
}

describe('OpenAPIContractView', () => {
  beforeEach(() => {
    mocks.getAdminOpenAPIContract.mockResolvedValue({
      openapi: '3.0.3',
      paths: {
        '/apps': {
          get: { tags: ['apps_routes'], summary: '应用列表', 'x-auth': 'user' },
          post: { tags: ['apps_routes'], summary: '创建应用', 'x-auth': 'admin' },
        },
        '/health': {
          get: { tags: ['home_misc_routes'], summary: '健康检查', 'x-auth': 'public' },
        },
      },
      components: { schemas: { AppResp: { type: 'object' } } },
    })
  })

  it('loads the contract and renders stats', async () => {
    const wrapper = mountView()
    await flushPromises()

    expect(mocks.getAdminOpenAPIContract).toHaveBeenCalledTimes(1)
    const text = wrapper.text()
    expect(text).toContain('admin.openapiContract.title')
    // 3 条接口 / 2 条路径 / 1 个结构
    expect(text).toContain('3')
    expect(text).toContain('2')
    expect(text).toContain('1')
  })
})
