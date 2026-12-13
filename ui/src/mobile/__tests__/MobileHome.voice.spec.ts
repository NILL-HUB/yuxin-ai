/**
 * 移动端首页语音手势（2026-12-12 真机 bug 回归）：
 * - 按住后必须捕获指针（setPointerCapture），手指滑出按钮仍能收到 move/up；
 * - 只跟随起始手指（其它 pointerId 的 move/up 被忽略）；
 * - 右滑>阈值 → 锁定持续收听；左滑 → 实时对话。
 */
import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import MobileHome from '@/mobile/MobileHome.vue'

const mocks = vi.hoisted(() => ({
  homeRoute: vi.fn(),
  placements: vi.fn(),
}))

vi.mock('js-audio-recorder', () => ({
  default: class {
    start() {
      return Promise.resolve()
    }
    stop() {
      return Promise.resolve()
    }
    getWAVBlob() {
      return new Blob()
    }
  },
}))

vi.mock('@/shared/services/assistant-agent', () => ({
  homeRoute: mocks.homeRoute,
}))

vi.mock('@/shared/services/conversation', () => ({
  getConversationPlacements: mocks.placements,
}))

vi.mock('@/shared/hooks/use-audio', () => ({
  useAudioToText: () => ({
    text: { value: '' },
    handleAudioToText: vi.fn(),
  }),
}))

vi.mock('@/shared/hooks/use-approvals-live', () => ({
  useApprovalsLive: () => ({
    attentionTotal: { value: 0 },
    start: vi.fn(),
    stop: vi.fn(),
  }),
}))

vi.mock('@/shared/utils/app-permissions', () => ({
  ensureInitialAppPermissions: vi.fn(async () => []),
  openAppPermissionSettings: vi.fn(),
  isNativeApp: () => false,
}))

vi.mock('@/shared/stores/account', () => ({
  useAccountStore: () => ({ account: { name: 'Tester' } }),
}))

/** jsdom 无 PointerEvent：用 Event + 属性覆盖构造组件可读的指针事件。 */
const pointer = (type: string, init: Record<string, unknown>) => {
  const event = new Event(type, { bubbles: true, cancelable: true })
  Object.assign(event, init)
  return event
}

const mountHome = async () => {
  mocks.placements.mockResolvedValue({ data: [] })
  mocks.homeRoute.mockResolvedValue({ data: { action: 'resume', conversation_id: 'c1' } })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/m/home', component: { template: '<div />' } },
      { path: '/m/chat', component: { template: '<div />' } },
      { path: '/m/session/new', component: { template: '<div />' } },
      { path: '/m/approvals', component: { template: '<div />' } },
      { path: '/m/mine', component: { template: '<div />' } },
    ],
  })
  await router.push('/m/home')
  await router.isReady()
  const wrapper = mount(MobileHome, {
    global: {
      plugins: [createPinia(), router],
      stubs: { RealtimeVoiceDock: true, MobilePlacePicker: true },
    },
  })
  await flushPromises()
  return wrapper
}

const pressMic = async (wrapper: ReturnType<typeof mount>, pointerId = 1, x = 100, y = 100) => {
  const mic = wrapper.find('.mh__mic')
  const capture = vi.fn()
  ;(mic.element as HTMLElement).setPointerCapture = capture
  mic.element.dispatchEvent(
    pointer('pointerdown', { pointerId, pointerType: 'touch', button: 0, clientX: x, clientY: y }),
  )
  await flushPromises()
  return capture
}

describe('MobileHome voice press', () => {
  it('captures the pointer and enters locked mode on right swipe', async () => {
    const wrapper = await mountHome()
    const capture = await pressMic(wrapper)

    expect(capture).toHaveBeenCalledWith(1)
    expect(wrapper.find('.mh__rec').exists()).toBe(true)

    window.dispatchEvent(pointer('pointermove', { pointerId: 1, clientX: 220, clientY: 100 }))
    await flushPromises()
    expect(wrapper.findAll('.mh__side.is-on')).toHaveLength(1)

    window.dispatchEvent(pointer('pointerup', { pointerId: 1, clientX: 220, clientY: 100 }))
    await flushPromises()
    expect(wrapper.find('.mh__lock-hint').exists()).toBe(true)
  })

  it('ignores moves/ups from other pointers', async () => {
    const wrapper = await mountHome()
    await pressMic(wrapper, 1)

    window.dispatchEvent(pointer('pointermove', { pointerId: 2, clientX: 400, clientY: 100 }))
    await flushPromises()
    expect(wrapper.findAll('.mh__side.is-on')).toHaveLength(0)

    window.dispatchEvent(pointer('pointerup', { pointerId: 2, clientX: 400, clientY: 100 }))
    await flushPromises()
    // 主手指仍按着：录音态保持，没有进入锁定
    expect(wrapper.find('.mh__rec').exists()).toBe(true)
    expect(wrapper.find('.mh__lock-hint').exists()).toBe(false)
  })

  it('enters live mode on left swipe', async () => {
    const wrapper = await mountHome()
    await pressMic(wrapper)

    window.dispatchEvent(pointer('pointermove', { pointerId: 1, clientX: -20, clientY: 100 }))
    window.dispatchEvent(pointer('pointerup', { pointerId: 1, clientX: -20, clientY: 100 }))
    await flushPromises()

    expect(wrapper.find('.mh__live').exists()).toBe(true)
  })
})
