import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import DesktopClientPanel from '@/user/components/DesktopClientPanel.vue'

vi.mock('@/shared/services/voiceprint', () => ({
  getVoiceprintStatus: vi.fn(),
  getVoiceprintVector: vi.fn(),
  saveVoiceprint: vi.fn(),
  deleteVoiceprint: vi.fn(),
}))
import {
  deleteVoiceprint,
  getVoiceprintStatus,
  getVoiceprintVector,
  saveVoiceprint,
} from '@/shared/services/voiceprint'
void deleteVoiceprint
void saveVoiceprint

// 生产标准：设置页只做「用户可自主决定」的事（开机自启 / 唤醒词 / 检查更新 /
// 平台退出），登录入口只在对话里按需出现；worker pid 收进诊断折叠。

const createApi = () => ({
  workersStatus: vi.fn().mockResolvedValue({
    os: { running: true, pid: 111 },
    browser: { running: true, pid: 222 },
    computer: { running: false },
    render: { running: true, pid: 444 },
  }),
  getWorkerVersions: vi.fn().mockResolvedValue({ os: { version: '1.0.0' } }),
  getLaunchAtLogin: vi.fn().mockResolvedValue(false),
  setLaunchAtLogin: vi.fn().mockResolvedValue(true),
  checkForUpdates: vi.fn().mockResolvedValue({ ok: true }),
  onUpdateStatus: vi.fn(() => () => {}),
  wakeStatus: vi.fn().mockResolvedValue({
    running: false,
    enabled: false,
    keyword: '小钰小钰',
    engine: 'vosk',
    voskModel: '',
  }),
  wakeEnable: vi.fn().mockResolvedValue({
    running: true,
    enabled: true,
    keyword: '小钰小钰',
    engine: 'vosk',
    voskModel: '',
  }),
  wakeDisable: vi.fn().mockResolvedValue({
    running: false,
    enabled: false,
    keyword: '小钰小钰',
    engine: 'vosk',
    voskModel: '',
  }),
  wakeConfigure: vi.fn().mockResolvedValue({
    running: false,
    enabled: false,
    keyword: '新唤醒词',
    engine: 'vosk',
    voskModel: '',
  }),
  wakeProbe: vi.fn().mockResolvedValue({ ready: true, reason: '', engine: 'vosk' }),
  platformLogout: vi.fn().mockResolvedValue({ ok: true }),
  platformSessions: vi.fn().mockResolvedValue({
    sessions: [
      { platform: 'xhs', name: '小红书', enabled: true, logged_in: true, status: 'ready' },
    ],
  }),
})

const mountPanel = async (api: ReturnType<typeof createApi>) => {
  Object.defineProperty(window, 'yujianwoDesktop', { configurable: true, value: api })
  const wrapper = mount(DesktopClientPanel, {
    global: {
      stubs: {
        'a-switch': {
          name: 'ASwitch',
          props: ['modelValue', 'loading', 'disabled'],
          emits: ['change'],
          template: '<button class="switch" :disabled="disabled" @click="$emit(\'change\', !modelValue)" />',
        },
        'a-button': {
          name: 'AButton',
          props: ['loading', 'disabled'],
          emits: ['click'],
          template: '<button class="btn" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
        },
        'a-input': {
          name: 'AInput',
          props: ['modelValue', 'disabled'],
          emits: ['update:modelValue', 'press-enter'],
          template: '<input class="input" :value="modelValue" />',
        },
      },
    },
  })
  await flushPromises()
  return wrapper
}

describe('DesktopClientPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(getVoiceprintStatus).mockResolvedValue({
      data: { enrolled: false, model_name: '', dimension: 0, updated_at: null },
    } as never)
  })

  it('renders the production sections without a platform login button', async () => {
    const api = createApi()
    const wrapper = await mountPanel(api)

    expect(wrapper.text()).toContain('通用')
    expect(wrapper.text()).toContain('语音唤醒')
    expect(wrapper.text()).toContain('平台账号')
    // 登录按钮不该出现在设置里：登录只走对话内按需卡片
    expect(wrapper.text()).not.toContain('打开登录')
    // 诊断默认折叠：首页级调试信息不默认暴露
    expect(wrapper.text()).not.toContain('pid 111')
  })

  it('opens diagnostics to show worker pids', async () => {
    const wrapper = await mountPanel(createApi())

    const diag = wrapper.findAll('button').find((b) => b.text().includes('诊断信息'))
    expect(diag).toBeTruthy()
    await diag!.trigger('click')

    expect(wrapper.text()).toContain('pid 111')
  })

  it('toggles wake word and sends the configured keyword', async () => {
    const api = createApi()
    const wrapper = await mountPanel(api)

    const switches = wrapper.findAll('.switch')
    // 第二个 switch 是唤醒词（第一个是开机自启）
    await switches[1].trigger('click')
    await flushPromises()

    expect(api.wakeEnable).toHaveBeenCalledWith('小钰小钰')
  })

  it('blocks enabling wake word when the engine is not ready', async () => {
    const api = createApi()
    api.wakeProbe.mockResolvedValue({ ready: false, reason: '缺少 vosk 依赖' })
    const wrapper = await mountPanel(api)

    const switches = wrapper.findAll('.switch')
    expect(switches[1].attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('缺少 vosk 依赖')
    // 桌面桥未提供声纹能力时，声纹录入区不渲染
    expect(wrapper.text()).not.toContain('录入声纹')
  })

  it('renders voiceprint enrollment when the desktop bridge supports it', async () => {
    const api = createApi()
    api.wakeProbe.mockResolvedValue({
      ready: true,
      reason: '',
      engine: 'sherpa_kws',
      voiceprint_ready: true,
    })
    Object.assign(api, {
      voiceprintStatus: vi.fn().mockResolvedValue({ ok: true, voiceprint_cached: false }),
      voiceprintEnroll: vi.fn(),
      voiceprintCache: vi.fn(),
      voiceprintClearLocal: vi.fn(),
      voiceprintVerify: vi.fn(),
    })
    vi.mocked(getVoiceprintStatus).mockResolvedValue({
      data: { enrolled: false, model_name: '', dimension: 0, updated_at: null },
    } as never)

    const wrapper = await mountPanel(api)

    expect(wrapper.text()).toContain('录入声纹')
    expect(wrapper.text()).toContain('仅本人说唤醒词才会唤醒')
    expect(wrapper.text()).toContain('未录入')
  })

  it('auto-syncs the cloud vector when this device has no cache', async () => {
    const api = createApi()
    api.wakeProbe.mockResolvedValue({
      ready: true,
      reason: '',
      engine: 'sherpa_kws',
      voiceprint_ready: true,
    })
    const voiceprintCache = vi.fn().mockResolvedValue({ ok: true, voiceprint_cached: true })
    Object.assign(api, {
      voiceprintStatus: vi.fn().mockResolvedValue({ ok: true, voiceprint_cached: false }),
      voiceprintEnroll: vi.fn(),
      voiceprintCache,
      voiceprintClearLocal: vi.fn(),
      voiceprintVerify: vi.fn(),
    })
    vi.mocked(getVoiceprintStatus).mockResolvedValue({
      data: { enrolled: true, model_name: 'campplus_zh-cn_16k', dimension: 192, updated_at: null },
    } as never)
    vi.mocked(getVoiceprintVector).mockResolvedValue({
      data: { embedding: 'AAA=', dimension: 192, model_name: 'campplus_zh-cn_16k', sample_count: 1 },
    } as never)

    const wrapper = await mountPanel(api)
    await flushPromises()

    expect(voiceprintCache).toHaveBeenCalledWith('AAA=')
    expect(wrapper.text()).toContain('本机已同步')
  })

  it('signs out a logged-in platform but offers no login entry', async () => {
    const api = createApi()
    const wrapper = await mountPanel(api)

    const logout = wrapper.findAll('button').find((b) => b.text().includes('退出登录'))
    expect(logout).toBeTruthy()
    await logout!.trigger('click')
    await flushPromises()

    expect(api.platformLogout).toHaveBeenCalledWith('xhs')
  })
})
