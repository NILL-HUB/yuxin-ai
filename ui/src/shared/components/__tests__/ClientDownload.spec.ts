import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import ClientDownloadButton from '@/shared/components/ClientDownloadButton.vue'
import ClientDownloadDialog from '@/shared/components/ClientDownloadDialog.vue'
import type { ClientDownloads } from '@/shared/services/client-downloads'

const mocks = vi.hoisted(() => ({
  getClientDownloads: vi.fn(),
  messageSuccess: vi.fn(),
  messageError: vi.fn(),
}))

vi.mock('@/shared/services/client-downloads', () => ({
  getClientDownloads: mocks.getClientDownloads,
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: {
    success: mocks.messageSuccess,
    error: mocks.messageError,
  },
}))

const AppButtonStub = {
  props: ['variant', 'size', 'iconOnly', 'title'],
  emits: ['click'],
  template: '<button type="button" @click="$emit(\'click\')"><slot name="icon" /><slot /></button>',
}

const AppModalStub = {
  props: ['visible', 'title', 'hideFooter', 'width'],
  template: '<div v-if="visible" data-testid="modal"><slot /></div>',
}

const AppConfirmDialogStub = {
  props: ['visible', 'data'],
  template: '<div data-testid="download-dialog">{{ visible ? "open" : "closed" }}</div>',
}

const EMPTY_DATA: ClientDownloads = {
  enabled: true,
  desktop: { available: false, url: '', version: '', size: 0, source: '' },
  android: { available: false, url: '', version: '', size: 0, source: '' },
}

const DESKTOP_DATA: ClientDownloads = {
  enabled: true,
  desktop: {
    available: true,
    url: 'https://cdn.example.com/yujianwo-setup-0.1.51.exe',
    version: '0.1.51',
    size: 433835312,
    source: 'latest_yml',
  },
  android: { available: false, url: '', version: '', size: 0, source: '' },
}

const mountButton = () =>
  mount(ClientDownloadButton, {
    global: {
      stubs: {
        AppButton: AppButtonStub,
        ClientDownloadDialog: AppConfirmDialogStub,
      },
    },
  })

describe('ClientDownloadButton', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders nothing when no platform is available', async () => {
    mocks.getClientDownloads.mockResolvedValue({ data: EMPTY_DATA, message: 'ok' })

    const wrapper = mountButton()
    await flushPromises()

    expect(wrapper.find('button').exists()).toBe(false)
  })

  it('renders nothing when the master switch is off', async () => {
    mocks.getClientDownloads.mockResolvedValue({
      data: { ...DESKTOP_DATA, enabled: false },
      message: 'ok',
    })

    const wrapper = mountButton()
    await flushPromises()

    expect(wrapper.find('button').exists()).toBe(false)
  })

  it('shows the entry and opens the dialog when a platform is available', async () => {
    mocks.getClientDownloads.mockResolvedValue({ data: DESKTOP_DATA, message: 'ok' })

    const wrapper = mountButton()
    await flushPromises()

    const button = wrapper.get('button')
    expect(button.text()).toContain('下载客户端')
    await button.trigger('click')

    expect(wrapper.get('[data-testid="download-dialog"]').text()).toBe('open')
  })

  it('stays hidden when the public endpoint fails', async () => {
    mocks.getClientDownloads.mockRejectedValue(new Error('network'))

    const wrapper = mountButton()
    await flushPromises()

    expect(wrapper.find('button').exists()).toBe(false)
  })
})

describe('ClientDownloadDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  const mountDialog = (data: ClientDownloads) =>
    mount(ClientDownloadDialog, {
      props: { visible: true, data },
      global: { stubs: { AppModal: AppModalStub } },
    })

  it('renders desktop version, size and download link', () => {
    const wrapper = mountDialog(DESKTOP_DATA)

    expect(wrapper.text()).toContain('桌面客户端')
    expect(wrapper.text()).toContain('版本 0.1.51')
    expect(wrapper.text()).toContain('安装包 414 MB')
    expect(wrapper.get('a.dl-download').attributes('href')).toBe(
      'https://cdn.example.com/yujianwo-setup-0.1.51.exe',
    )
  })

  it('shows the empty state when nothing is available', () => {
    const wrapper = mountDialog(EMPTY_DATA)

    expect(wrapper.text()).toContain('暂无可用安装包')
  })
})

describe('ClientDownloadButton 在原生壳/桌面壳内隐藏', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.resetModules()
  })

  it('Capacitor 原生壳内不渲染下载入口（已在 App 里，不该再提示下载 App）', async () => {
    mocks.getClientDownloads.mockResolvedValue({ data: DESKTOP_DATA, message: 'ok' })
    vi.doMock('@/shared/utils/native-bridge', () => ({ isNativeApp: () => true }))
    vi.doMock('@/shared/config', () => ({ isDesktopClient: () => false }))

    const { default: Button } = await import('@/shared/components/ClientDownloadButton.vue')
    const wrapper = mount(Button, {
      global: {
        stubs: { AppButton: AppButtonStub, ClientDownloadDialog: AppConfirmDialogStub },
      },
    })
    await flushPromises()

    expect(wrapper.find('button').exists()).toBe(false)
  })

  it('桌面客户端内不渲染下载入口（同理，已经在桌面端里了）', async () => {
    mocks.getClientDownloads.mockResolvedValue({ data: DESKTOP_DATA, message: 'ok' })
    vi.doMock('@/shared/utils/native-bridge', () => ({ isNativeApp: () => false }))
    vi.doMock('@/shared/config', () => ({ isDesktopClient: () => true }))

    const { default: Button } = await import('@/shared/components/ClientDownloadButton.vue')
    const wrapper = mount(Button, {
      global: {
        stubs: { AppButton: AppButtonStub, ClientDownloadDialog: AppConfirmDialogStub },
      },
    })
    await flushPromises()

    expect(wrapper.find('button').exists()).toBe(false)
  })

  it('普通 Web 端仍然渲染（对照用例，防止过度隐藏）', async () => {
    mocks.getClientDownloads.mockResolvedValue({ data: DESKTOP_DATA, message: 'ok' })
    vi.doMock('@/shared/utils/native-bridge', () => ({ isNativeApp: () => false }))
    vi.doMock('@/shared/config', () => ({ isDesktopClient: () => false }))

    const { default: Button } = await import('@/shared/components/ClientDownloadButton.vue')
    const wrapper = mount(Button, {
      global: {
        stubs: { AppButton: AppButtonStub, ClientDownloadDialog: AppConfirmDialogStub },
      },
    })
    await flushPromises()

    expect(wrapper.find('button').exists()).toBe(true)
  })
})
