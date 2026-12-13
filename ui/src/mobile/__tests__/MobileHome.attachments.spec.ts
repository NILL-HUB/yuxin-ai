/**
 * 移动端首页「+」附件（2026-12-13）：
 * - 输入框左侧有附件按钮，选中的文件进入 chips；
 * - 只发附件（无文本）也要能进位置选择并交接给对话页；
 * - 文本 + 附件走 home-route 的 resume 分支时附件一起交接；
 * - 纯文本消息不得带上一次未消费的残留附件。
 *
 * 上传执行本身由 useChatAttachments 的测试覆盖，这里用替身只验证
 * 「首页选择 → 提交 → 交接槽」这条接线。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { defineComponent } from 'vue'

import MobileHome from '@/mobile/MobileHome.vue'
import {
  clearMobileAttachments,
  stageMobileAttachments,
  takeMobileAttachments,
} from '@/mobile/pending-mobile-attachments'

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

// 替身只模拟「上传成功后把 URL 写进宿主的 refs」，真实分类/校验不在本测试范围。
vi.mock('@/shared/hooks/use-chat-attachments', async () => {
  const { ref } = await import('vue')
  return {
    useChatAttachments: (options: {
      imageUrls: { value: string[] }
      documentKeys: { value: string[] }
    }) => ({
      uploadLoading: ref(false),
      handleFiles: async (files: File[]) => {
        for (const file of files) {
          if (file.type.startsWith('image/')) {
            options.imageUrls.value.push(`https://cdn/${file.name}`)
          } else {
            options.documentKeys.value.push(`upload/${file.name}`)
          }
        }
        return { rejections: [] }
      },
    }),
  }
})

const PlacePickerStub = defineComponent({
  name: 'MobilePlacePicker',
  props: { visible: { type: Boolean, default: false } },
  emits: ['update:visible', 'select'],
  template: '<div class="picker-stub" />',
})

const mountHome = async () => {
  mocks.placements.mockResolvedValue({ data: [] })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/m/home', component: { template: '<div />' } },
      { path: '/m/session/new', component: { template: '<div />' } },
      { path: '/m/session/:id', component: { template: '<div />' } },
    ],
  })
  await router.push('/m/home')
  await router.isReady()
  const wrapper = mount(MobileHome, {
    global: {
      plugins: [createPinia(), router],
      stubs: { RealtimeVoiceDock: true, MobilePlacePicker: PlacePickerStub },
    },
  })
  await flushPromises()
  const picker = wrapper.findComponent(PlacePickerStub)
  return { wrapper, router, picker }
}

const enterTyping = async (wrapper: ReturnType<typeof mount>) => {
  await wrapper.find('.mh__kb').trigger('click')
  await flushPromises()
}

const pickFile = async (
  wrapper: ReturnType<typeof mount>,
  name = 'pic.png',
  type = 'image/png',
) => {
  const input = wrapper.find('input.m-hidden')
  const file = new File(['x'], name, { type })
  Object.defineProperty(input.element, 'files', {
    value: [file],
    configurable: true,
  })
  await input.trigger('change')
  await flushPromises()
}

describe('MobileHome attachments', () => {
  beforeEach(() => {
    clearMobileAttachments()
  })

  it('shows the + button and submits attachments without text', async () => {
    const { wrapper, router, picker } = await mountHome()
    await enterTyping(wrapper)

    expect(wrapper.find('.mh__attach').exists()).toBe(true)

    await pickFile(wrapper)
    const chips = wrapper.findAll('.mh__attach-chip')
    expect(chips).toHaveLength(1)
    expect(chips[0].text()).toContain('×1')

    await wrapper.find('.mh__composer').trigger('submit')
    await flushPromises()
    expect(picker.props('visible')).toBe(true)

    picker.vm.$emit('select', { type: 'cloud', deviceId: '' })
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/m/session/new')
    expect(router.currentRoute.value.query.draft).toBeUndefined()
    expect(takeMobileAttachments()?.imageUrls).toEqual(['https://cdn/pic.png'])
  })

  it('carries attachments along with text on the resume branch', async () => {
    mocks.homeRoute.mockResolvedValue({
      data: { decision: 'resume', conversation_id: 'c1' },
    })
    const { wrapper, router } = await mountHome()
    await enterTyping(wrapper)
    await wrapper.find('textarea').setValue('继续做这个')
    await pickFile(wrapper)

    await wrapper.find('.mh__composer').trigger('submit')
    await flushPromises()

    expect(mocks.homeRoute).toHaveBeenCalledWith('继续做这个')
    expect(router.currentRoute.value.path).toBe('/m/session/c1')
    expect(router.currentRoute.value.query.draft).toBe('继续做这个')
    expect(takeMobileAttachments()?.imageUrls).toEqual(['https://cdn/pic.png'])
  })

  it('does not leak a stale staged attachment into a text-only message', async () => {
    stageMobileAttachments({ imageUrls: ['https://cdn/stale.png'] })
    mocks.homeRoute.mockResolvedValue({ data: { decision: 'new' } })
    const { wrapper, picker } = await mountHome()
    await enterTyping(wrapper)
    await wrapper.find('textarea').setValue('只发文字')
    await wrapper.find('.mh__composer').trigger('submit')
    await flushPromises()

    expect(picker.props('visible')).toBe(true)
    picker.vm.$emit('select', { type: 'cloud', deviceId: '' })
    await flushPromises()

    expect(takeMobileAttachments()).toBeNull()
  })
})
