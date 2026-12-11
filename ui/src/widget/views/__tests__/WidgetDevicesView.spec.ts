import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  devices: [] as Array<Record<string, unknown>>,
  list: vi.fn(),
  update: vi.fn(),
  revoke: vi.fn(),
}))

vi.mock('@/shared/services/desktop-device', () => ({
  listDesktopDevices: mocks.list,
  updateDesktopDevice: mocks.update,
  revokeDesktopDevice: mocks.revoke,
}))

import AppConfirmModal from '@/shared/components/AppConfirmModal.vue'
import WidgetDevicesView from '@/widget/views/WidgetDevicesView.vue'

const device = (overrides: Record<string, unknown> = {}) => ({
  device_id: 'dev-1',
  name: '我的台式机',
  platform: 'windows',
  bridge_origin: 'http://127.0.0.1:9876',
  is_default: true,
  status: 'online',
  last_seen_at: null,
  ...overrides,
})

// AppConfirmModal 基于 a-modal：测试里用渲染函数透传插槽，保持确认按钮可点。
const AModalStub = defineComponent({
  setup(_props, { slots }) {
    return () => h('div', { class: 'a-modal-stub' }, slots.default?.())
  },
})

const mountView = () =>
  mount(WidgetDevicesView, {
    props: { visible: true },
    global: {
      stubs: {
        'a-modal': AModalStub,
      },
    },
  })

describe('WidgetDevicesView', () => {
  beforeEach(() => {
    mocks.devices = [device()]
    mocks.list.mockImplementation(async () => ({ data: mocks.devices }))
    mocks.update.mockImplementation(async (id: string, payload: Record<string, unknown>) => ({
      data: { ...device({ device_id: id }), ...payload },
    }))
    mocks.revoke.mockImplementation(async () => ({ data: { revoked: true } }))
  })

  it('loads and renders devices with status', async () => {
    const wrapper = mountView()
    await flushPromises()

    expect(mocks.list).toHaveBeenCalledTimes(1)
    expect(wrapper.get('.wd-name').text()).toBe('我的台式机')
    // 展示层按平台格式化（不再原样输出 process.platform 的 windows/win32）
    expect(wrapper.text()).toContain('Windows')
  })

  it('renames a device via PATCH', async () => {
    const wrapper = mountView()
    await flushPromises()

    await wrapper.get('.wd-btn.ghost').trigger('click')
    const input = wrapper.get('input.wd-input')
    await input.setValue('书房电脑')
    await wrapper.findAll('.wd-btn.main').at(0)!.trigger('click')
    await flushPromises()

    expect(mocks.update).toHaveBeenCalledWith('dev-1', { name: '书房电脑' })
    expect(wrapper.text()).toContain('书房电脑')
  })

  it('unbinds only after confirmation and reloads the list', async () => {
    const wrapper = mountView()
    await flushPromises()

    await wrapper.get('.wd-btn.danger').trigger('click')
    expect(mocks.revoke).not.toHaveBeenCalled()

    const modal = wrapper.findComponent(AppConfirmModal)
    expect(modal.props('visible')).toBe(true)
    // 解绑成功后服务端不再返回该设备（同机旧身份也会被一并收敛）
    mocks.devices = []
    modal.vm.$emit('confirm')
    await flushPromises()

    expect(mocks.revoke).toHaveBeenCalledWith('dev-1')
    // 解绑后重新拉列表，而不是只删本地这条（否则与服务端不一致）
    expect(mocks.list).toHaveBeenCalledTimes(2)
    expect(wrapper.find('.wd-name').exists()).toBe(false)
  })

  it('does not offer actions for a revoked device row', async () => {
    // 后端默认不返回已解绑设备；若显式带出（排障/并发），只读展示，不再给解绑按钮
    mocks.devices = [device({ status: 'revoked', is_default: false })]
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.find('.wd-btn.danger').exists()).toBe(false)
    expect(wrapper.text()).toContain('该设备已解绑')
  })

  it('emits back for the mine root view', async () => {
    const wrapper = mountView()
    await flushPromises()

    await wrapper.get('.wd-back').trigger('click')
    expect(wrapper.emitted('back')).toHaveLength(1)
  })
})
