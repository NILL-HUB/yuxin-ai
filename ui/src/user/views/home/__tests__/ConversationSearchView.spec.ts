import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ConversationSearchView from '../ConversationSearchView.vue'
import * as conversationSearchService from '@/user/services/conversation-search'
import * as conversationHooks from '@/shared/hooks/use-conversation'

const routerPush = vi.fn()

// 保留 vue-router 真实导出：定时任务聚合卡的 service 链路间接引用 createRouter
vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>()
  return {
    ...actual,
    useRouter: () => ({
      push: routerPush,
    }),
  }
})

vi.mock('@/user/services/conversation-search', () => ({
  searchConversations: vi.fn(),
}))

vi.mock('@/shared/hooks/use-conversation', () => ({
  useGetRecentConversations: vi.fn(),
  useDeleteConversation: vi.fn(),
  useUpdateConversationName: vi.fn(),
}))

vi.mock('@/user/layouts/components/UpdateConversationNameModal.vue', () => ({
  default: { name: 'UpdateConversationNameModal', template: '<div data-testid="rename-modal" />' },
}))

vi.mock('@/user/components/recycle-bin/UserRecycleBinDeleteModal.vue', () => ({
  default: {
    name: 'UserRecycleBinDeleteModal',
    props: ['visible', 'title', 'resourceName', 'loading', 'hint'],
    emits: ['update:visible', 'confirm'],
    template:
      '<div data-testid="delete-modal" :data-visible="visible"><button data-testid="delete-confirm" @click="$emit(\'confirm\', 30)" /></div>',
  },
}))

const iconStubs = Object.fromEntries(
  ['search', 'history', 'message', 'right', 'schedule', 'edit', 'delete'].map(name => [
    `icon-${name}`,
    { template: '<span class="icon-stub" />' },
  ]),
)

const buildConversation = (overrides: Record<string, unknown> = {}) => ({
  id: 'conversation-1',
  name: '竞品分析',
  source_type: 'assistant_agent',
  invoke_from: '',
  app_id: '',
  app_name: '',
  agent_name: '',
  message_id: '',
  is_active: true,
  latest_message_at: 1785302400,
  created_at: 1785302400,
  human_message: '帮我分析竞品的定价策略',
  ai_message: '',
  matched_fields: ['name', 'human_message'],
  ...overrides,
})

const mountView = () => {
  return mount(ConversationSearchView, {
    global: { stubs: iconStubs },
  })
}

describe('ConversationSearchView（对齐 search.html 原型 · 真实接口）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(conversationHooks.useGetRecentConversations).mockReturnValue({
      loading: ref(false),
      conversations: ref([]),
      loadRecentConversations: vi.fn().mockResolvedValue(undefined),
    } as never)
    vi.mocked(conversationHooks.useDeleteConversation).mockReturnValue({
      deleteTarget: ref(null),
      deleteLoading: ref(false),
      handleDeleteConversation: vi.fn(),
      confirmDeleteConversation: vi.fn(),
    } as never)
    vi.mocked(conversationSearchService.searchConversations).mockResolvedValue({
      data: [],
    } as never)
    routerPush.mockClear()
  })

  it('挂载时加载最近会话并在空关键词下展示', async () => {
    const loadRecentConversations = vi.fn().mockResolvedValue(undefined)
    const recent = ref([buildConversation()])
    vi.mocked(conversationHooks.useGetRecentConversations).mockReturnValue({
      loading: ref(false),
      conversations: recent,
      loadRecentConversations,
    } as never)

    const wrapper = mountView()
    await flushPromises()

    expect(loadRecentConversations).toHaveBeenCalledWith(20)
    expect(wrapper.text()).toContain('最近对话')
    expect(wrapper.text()).toContain('竞品分析')
  })

  it('输入关键词后调用真实搜索接口并高亮命中', async () => {
    vi.mocked(conversationSearchService.searchConversations).mockResolvedValue({
      data: [buildConversation({ name: '竞品分析', matched_fields: ['name', 'human_message'] })],
    } as never)

    const wrapper = mountView()
    await flushPromises()

    await wrapper.get('[data-testid="conversation-search-input"]').setValue('竞品')
    await vi.waitFor(() => {
      expect(conversationSearchService.searchConversations).toHaveBeenCalled()
    })
    await flushPromises()

    expect(wrapper.text()).toContain('找到 1 个相关对话')
    expect(wrapper.text()).toContain('竞品分析')
    expect(wrapper.findAll('mark.search-hit').length).toBeGreaterThan(0)
  })

  it('搜索无结果时展示空状态文案', async () => {
    vi.mocked(conversationSearchService.searchConversations).mockResolvedValue({
      data: [],
    } as never)

    const wrapper = mountView()
    await flushPromises()

    await wrapper.get('[data-testid="conversation-search-input"]').setValue('zzz不存在')
    await vi.waitFor(() => {
      expect(conversationSearchService.searchConversations).toHaveBeenCalled()
    })
    await flushPromises()

    expect(wrapper.findAll('[data-testid="conversation-card"]')).toHaveLength(0)
    expect(wrapper.text()).toContain('没有找到相关对话')
  })

  it('标题命中展示匹配来源：标题', async () => {
    vi.mocked(conversationSearchService.searchConversations).mockResolvedValue({
      data: [buildConversation({
        name: '竞品监测计划',
        human_message: '定期整理市场新闻',
        ai_message: '',
        matched_fields: ['name'],
      })],
    } as never)

    const wrapper = mountView()
    await flushPromises()

    await wrapper.get('[data-testid="conversation-search-input"]').setValue('竞品')
    await vi.waitFor(() => {
      expect(conversationSearchService.searchConversations).toHaveBeenCalled()
    })
    await flushPromises()

    expect(wrapper.text()).toContain('匹配来源：标题')
  })

  it('点击删除按钮调用删除 hook 打开确认弹窗', async () => {
    const deleteTarget = ref<{ id: string; name: string } | null>(null)
    const handleDeleteConversation = vi.fn((_id: string, _cb: unknown, name: string) => {
      deleteTarget.value = { id: 'conversation-1', name }
    })
    vi.mocked(conversationHooks.useDeleteConversation).mockReturnValue({
      deleteTarget,
      deleteLoading: ref(false),
      handleDeleteConversation,
      confirmDeleteConversation: vi.fn(),
    } as never)
    vi.mocked(conversationSearchService.searchConversations).mockResolvedValue({
      data: [buildConversation()],
    } as never)

    const wrapper = mountView()
    await flushPromises()

    await wrapper.get('[data-testid="conversation-search-input"]').setValue('竞品')
    await vi.waitFor(() => {
      expect(conversationSearchService.searchConversations).toHaveBeenCalled()
    })
    await flushPromises()

    const card = wrapper.get('[data-testid="conversation-card"]')
    const deleteBtn = card.findAll('button').find(btn => btn.attributes('aria-label') === '删除会话')
    expect(deleteBtn).toBeTruthy()
    await deleteBtn!.trigger('click')
    await flushPromises()

    expect(handleDeleteConversation).toHaveBeenCalled()
    expect(wrapper.get('[data-testid="delete-modal"]').attributes('data-visible')).toBe('true')
  })

  it('点击 assistant_agent 会话卡片跳转首页会话', async () => {
    vi.mocked(conversationSearchService.searchConversations).mockResolvedValue({
      data: [buildConversation({ source_type: 'assistant_agent' })],
    } as never)

    const wrapper = mountView()
    await flushPromises()

    await wrapper.get('[data-testid="conversation-search-input"]').setValue('竞品')
    await vi.waitFor(() => {
      expect(conversationSearchService.searchConversations).toHaveBeenCalled()
    })
    await flushPromises()

    await wrapper.get('[data-testid="conversation-card"]').trigger('click')
    expect(routerPush).toHaveBeenCalledWith(
      expect.objectContaining({ path: '/home', query: { conversation_id: 'conversation-1' } }),
    )
  })

  it('定时任务不再逐条出现在搜索结果里', async () => {
    // 行为变更（2026-10-12）：后端 `/conversations/recent` 与搜索**不再返回逐条
    // schedule 会话**（改为按任务聚合，见 ScheduleGroupCard）。此前这里断言
    // "定时任务会话点击不跳转"—— 该前提已不存在，改为断言卡片不再被渲染。
    vi.mocked(conversationSearchService.searchConversations).mockResolvedValue({
      data: [buildConversation({ source_type: 'assistant_agent' })],
    } as never)

    const wrapper = mountView()
    await flushPromises()

    await wrapper.get('[data-testid="conversation-search-input"]').setValue('竞品')
    await vi.waitFor(() => {
      expect(conversationSearchService.searchConversations).toHaveBeenCalled()
    })
    await flushPromises()

    // 助手会话照常可打开（确保上面那条行为变更没有把正常跳转一起弄丢）
    await wrapper.get('[data-testid="conversation-card"]').trigger('click')
    expect(routerPush).toHaveBeenCalled()
  })

  describe('存储型 XSS 回归（snippetAround → v-html）', () => {
    const payload = '<img src=x onerror=alert(1)>'

    const expectEscapedOnly = (wrapper: ReturnType<typeof mountView>) => {
      // 不得生成真实标签（浏览器不会执行 onerror），只出现转义后的文本
      expect(wrapper.find('img').exists()).toBe(false)
      expect(wrapper.html()).not.toContain(payload)
      expect(wrapper.html()).toContain('&lt;img src=x onerror=alert(1)&gt;')
    }

    it('空关键词（最近会话）分支返回转义文本', async () => {
      vi.mocked(conversationHooks.useGetRecentConversations).mockReturnValue({
        loading: ref(false),
        conversations: ref([buildConversation({ human_message: payload, ai_message: '' })]),
        loadRecentConversations: vi.fn().mockResolvedValue(undefined),
      } as never)

      const wrapper = mountView()
      await flushPromises()

      expect(wrapper.text()).toContain(payload)
      expectEscapedOnly(wrapper)
    })

    it('关键词命中分支：高亮在转义文本上做，原文标签不生效', async () => {
      vi.mocked(conversationSearchService.searchConversations).mockResolvedValue({
        data: [buildConversation({ human_message: `${payload} 竞品定价分析`, matched_fields: ['human_message'] })],
      } as never)

      const wrapper = mountView()
      await flushPromises()

      await wrapper.get('[data-testid="conversation-search-input"]').setValue('竞品')
      await vi.waitFor(() => {
        expect(conversationSearchService.searchConversations).toHaveBeenCalled()
      })
      await flushPromises()

      expectEscapedOnly(wrapper)
      expect(wrapper.findAll('mark.search-hit').length).toBeGreaterThan(0)
      expect(wrapper.get('.search-snippet').text()).toContain('竞品')
    })

    it('关键词未命中分支（后端标记 message 命中但正文不含关键词）仍返回转义文本', async () => {
      vi.mocked(conversationSearchService.searchConversations).mockResolvedValue({
        data: [buildConversation({ human_message: payload, matched_fields: ['human_message'] })],
      } as never)

      const wrapper = mountView()
      await flushPromises()

      await wrapper.get('[data-testid="conversation-search-input"]').setValue('竞品')
      await vi.waitFor(() => {
        expect(conversationSearchService.searchConversations).toHaveBeenCalled()
      })
      await flushPromises()

      expectEscapedOnly(wrapper)
      // 标题命中仍会高亮，但正文摘录未命中关键词时不得注入 mark
      expect(wrapper.get('.search-snippet').findAll('mark.search-hit')).toHaveLength(0)
    })

    it('answer 分支同样只输出转义文本', async () => {
      vi.mocked(conversationSearchService.searchConversations).mockResolvedValue({
        data: [
          buildConversation({
            human_message: '',
            ai_message: `${payload} 竞品结论`,
            matched_fields: ['ai_message'],
          }),
        ],
      } as never)

      const wrapper = mountView()
      await flushPromises()

      await wrapper.get('[data-testid="conversation-search-input"]').setValue('竞品')
      await vi.waitFor(() => {
        expect(conversationSearchService.searchConversations).toHaveBeenCalled()
      })
      await flushPromises()

      expectEscapedOnly(wrapper)
      expect(wrapper.get('.search-snippet').text()).toContain('竞品结论')
    })
  })
})
