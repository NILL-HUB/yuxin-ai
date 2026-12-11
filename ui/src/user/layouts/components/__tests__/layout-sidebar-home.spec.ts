import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import LayoutSidebar from '@/user/layouts/components/LayoutSidebar.vue'
import { HOME_NEW_CONVERSATION_QUERY_KEY } from '@/user/views/pages/home-new-conversation'

const mocks = vi.hoisted(() => ({
  loggedIn: true,
  adminLoggedIn: false,
  routerPush: vi.fn(),
  routerReplace: vi.fn(),
  route: {
    path: '/space/apps',
    query: {} as Record<string, unknown>,
    params: {} as Record<string, unknown>,
  },
  recentConversations: [] as Record<string, unknown>[],
  recentConversationsRef: undefined as { value: Record<string, unknown>[] } | undefined,
  allRecentConversations: [] as Record<string, unknown>[],
  loadRecentConversations: vi.fn(),
  handleDeleteConversation: vi.fn(),
  batchDeleteConversations: vi.fn(),
  approvalsAttention: undefined as { value: number } | undefined,
}))

// 用 importOriginal 保留 vue-router 的真实导出：定时任务聚合卡经
// `services/conversation → utils/request → router` 间接引用 `createRouter`，
// 只 mock 部分导出会让该链路在加载期崩掉（组件本身确实依赖 router）。
vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>()
  return {
    ...actual,
    useRoute: () => mocks.route,
    useRouter: () => ({
      push: mocks.routerPush,
      replace: mocks.routerReplace,
    }),
  }
})

vi.mock('@/shared/stores/credential', () => ({
  useCredentialStore: () => ({
    credential: {},
  }),
}))

// 同样保留真实导出：聚合卡的 service 链路会取访问令牌
vi.mock('@/shared/utils/auth', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/utils/auth')>()
  return {
    ...actual,
    isCredentialLoggedIn: () => mocks.loggedIn,
  }
})

vi.mock('@/shared/utils/admin-auth', () => ({
  getStoredAdminCredential: () => ({ access_token: mocks.adminLoggedIn ? 'admin-token' : '', expire_at: mocks.adminLoggedIn ? 1893456000 : 0 }),
  isAdminCredentialLoggedIn: () => mocks.adminLoggedIn,
}))

vi.mock('@/shared/hooks/use-conversation', async () => {
  const { ref } = await import('vue')
  if (!mocks.recentConversationsRef) {
    mocks.recentConversationsRef = ref([])
  }
  return {
    useGetRecentConversations: () => ({
      loading: ref(false),
      conversations: mocks.recentConversationsRef,
      loadRecentConversations: mocks.loadRecentConversations,
    }),
    useDeleteConversation: () => ({
      handleDeleteConversation: mocks.handleDeleteConversation,
    }),
    useBatchDeleteConversations: () => ({
      loading: ref(false),
      handleBatchDeleteConversations: mocks.batchDeleteConversations,
    }),
  }
})

// 审批角标数据源：真实 hook 会起轮询/订阅，单测里只注入计数。
vi.mock('@/shared/hooks/use-approvals-live', async () => {
  const { ref } = await import('vue')
  mocks.approvalsAttention = ref(0)
  return {
    APPROVALS_REFRESH_EVENT: 'approvals:refresh',
    useApprovalsLive: () => ({
      attentionTotal: mocks.approvalsAttention,
      start: vi.fn(),
      stop: vi.fn(),
      refreshAll: vi.fn(),
      reset: vi.fn(),
    }),
  }
})

const slotStub = {
  template: '<div><slot /><slot name="icon" /><slot name="content" /></div>',
}

const mountSidebar = (props: Record<string, unknown> = {}) => {
  return mount(LayoutSidebar, {
    props,
    global: {
      stubs: {
        RouterLink: {
          props: ['to'],
          template: '<a :data-to="to"><slot /></a>',
        },
        'a-button': {
          template: '<button type="button"><slot /><slot name="icon" /></button>',
        },
        'a-dropdown': slotStub,
        'a-doption': slotStub,
        'a-skeleton': slotStub,
        'a-skeleton-line': true,
        'a-checkbox': {
          template: '<label class="checkbox-stub"><slot /></label>',
        },
        AppConfirmModal: {
          props: ['visible'],
          emits: ['confirm', 'update:visible'],
          template: `<div :data-visible="String(visible)"><button class="confirm-ok" type="button" @click="$emit('confirm')">ok</button><slot /></div>`,
        },
        UpdateConversationNameModal: true,
        IconHome: true,
        IconHomeFull: true,
        IconSpace: true,
        IconSpaceFull: true,
        IconApps: true,
        IconMessage: true,
        IconMore: true,
        IconEdit: true,
        IconDelete: true,
        IconDown: true,
        IconUp: true,
      },
    },
  })
}

describe('LayoutSidebar home navigation', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.loggedIn = true
    mocks.adminLoggedIn = false
    mocks.route.path = '/space/apps'
    mocks.route.query = {}
    mocks.route.params = {}
    mocks.loadRecentConversations.mockReset()
    mocks.batchDeleteConversations.mockReset()
    mocks.batchDeleteConversations.mockResolvedValue({ data: { deleted_count: 0, failed_ids: [] } })
    mocks.recentConversations.splice(0, mocks.recentConversations.length)
    if (mocks.recentConversationsRef) {
      mocks.recentConversationsRef.value = []
    }
    mocks.allRecentConversations.splice(0, mocks.allRecentConversations.length)
    if (mocks.approvalsAttention) {
      mocks.approvalsAttention.value = 0
    }
  })

  it('uses the new conversation entry as the only primary home entry', async () => {
    const wrapper = mountSidebar()
    await flushPromises()

    expect(wrapper.find('[data-testid="sidebar-home-new-conversation"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="sidebar-new-conversation"]').exists()).toBe(true)
  })

  it('starts a new conversation when a logged-in user clicks the primary entry', async () => {
    const wrapper = mountSidebar()
    await flushPromises()

    await wrapper.get('[data-testid="sidebar-new-conversation"]').trigger('click')

    expect(mocks.routerPush).toHaveBeenCalledWith({
      path: '/home',
      query: expect.objectContaining({
        [HOME_NEW_CONVERSATION_QUERY_KEY]: expect.any(String),
      }),
    })
  })

  it('keeps anonymous new-conversation clicks as plain home navigation', async () => {
    mocks.loggedIn = false

    const wrapper = mountSidebar()
    await flushPromises()

    await wrapper.get('[data-testid="sidebar-new-conversation"]').trigger('click')

    expect(mocks.routerPush).toHaveBeenCalledWith('/home')
  })

  it('hides resource orchestration from customer sidebar', async () => {
    const wrapper = mountSidebar()
    await flushPromises()

    expect(wrapper.findAll('a[data-to="/admin/apps"]')).toHaveLength(0)
    expect(wrapper.text()).not.toContain('资源编排')
  })

  it('never shows resource orchestration, even for logged-in admins', async () => {
    mocks.adminLoggedIn = true

    const wrapper = mountSidebar()
    await flushPromises()

    expect(wrapper.findAll('a[data-to="/admin/apps"]')).toHaveLength(0)
    expect(wrapper.text()).not.toContain('资源编排')
  })

  it('does not expose admin console entry in customer sidebar', async () => {
    const wrapper = mountSidebar()
    await flushPromises()

    expect(wrapper.findAll('a[data-to="/admin"]')).toHaveLength(0)
    expect(wrapper.findAll('a[data-to="/admin/login"]')).toHaveLength(0)
    expect(wrapper.text()).not.toContain('管理后台')
    expect(wrapper.text()).not.toContain('管理控制台')
  })

  it('never exposes admin console entry, even for logged-in admins', async () => {
    mocks.adminLoggedIn = true

    const wrapper = mountSidebar()
    await flushPromises()

    expect(wrapper.findAll('a[data-to="/admin"]')).toHaveLength(0)
    expect(wrapper.findAll('a[data-to="/admin/apps"]')).toHaveLength(0)
    expect(wrapper.text()).not.toContain('管理后台')
    expect(wrapper.text()).not.toContain('资源编排')
  })

  it('shows regular user entries without showcase', async () => {
    const wrapper = mountSidebar()
    await flushPromises()

    const newConversationButton = wrapper.find('[data-testid="sidebar-new-conversation"]')
    expect(newConversationButton.exists()).toBe(true)
    expect(wrapper.find('[data-testid="sidebar-home-new-conversation"]').exists()).toBe(false)

    const navLinks = wrapper.findAll('a[data-to]')
    expect(navLinks).toHaveLength(10)

    const tos = navLinks.map((link) => link.attributes('data-to'))
    expect(tos).toContain('/search')
    expect(tos).toContain('/memory')
    expect(tos).toContain('/my-knowledge')
    expect(tos).toContain('/my-apps')
    expect(tos).toContain('/files')
    expect(tos).toContain('/recycle-bin')
    expect(tos).not.toContain('/devices')
    expect(tos).toContain('/approvals')
    expect(tos).not.toContain('/external-data-sources')
    expect(tos).not.toContain('/showcase')
    expect(tos).toContain('/schedules')
    expect(tos).toContain('/membership')
    expect(tos).not.toContain('/studio')
    expect(tos).toContain('/store/public-apps')

    expect(wrapper.findAll('a[data-to="/store/workflows"]')).toHaveLength(0)
    expect(wrapper.findAll('a[data-to="/store/skills"]')).toHaveLength(0)
    expect(wrapper.findAll('a[data-to="/store/tools"]')).toHaveLength(0)
    expect(wrapper.findAll('a[data-to="/store/mcp"]')).toHaveLength(0)
    expect(wrapper.findAll('a[data-to="/openapi"]')).toHaveLength(0)
    expect(wrapper.findAll('a[data-to="/space/apps"]')).toHaveLength(0)
    expect(wrapper.findAll('a[data-to="/admin"]')).toHaveLength(0)
    expect(wrapper.findAll('a[data-to="/admin/apps"]')).toHaveLength(0)
  })

  it('only marks the new conversation entry as selected on the new-conversation page', async () => {
    mocks.route.path = '/search'
    const wrapper = mountSidebar()
    await flushPromises()

    const button = wrapper.get('[data-testid="sidebar-new-conversation"]')
    expect(button.classes()).toContain('bg-brand-soft')
    expect(button.classes()).not.toContain('ring-2')

    mocks.route.path = '/home'
    const homeWrapper = mountSidebar()
    await flushPromises()
    const homeButton = homeWrapper.get('[data-testid="sidebar-new-conversation"]')
    expect(homeButton.classes()).toContain('bg-brand')
    expect(homeButton.classes()).toContain('ring-2')
  })

  it('renders the approvals pending count as a numeric badge when collapsed', async () => {
    mocks.approvalsAttention!.value = 5
    const wrapper = mountSidebar({ collapsed: true })
    await flushPromises()

    const badge = wrapper.get('[data-testid="sidebar-approvals-badge"]')
    expect(badge.text()).toBe('5')
    expect(badge.text()).not.toBe('NaN')
  })

  it('loads more recent conversations when the sidebar list reaches the bottom', async () => {
    mocks.allRecentConversations = Array.from({ length: 80 }, (_item, index) => ({
      id: `conversation-${index + 1}`,
      name: `Conversation ${index + 1}`,
      source_type: index % 2 === 0 ? 'assistant_agent' : 'app_debugger',
      app_id: index % 2 === 0 ? '' : `app-${index + 1}`,
      message_id: `message-${index + 1}`,
      // 全部落在「更早」分组，保证分组口径与运行时刻无关
      latest_message_at: 1,
    }))
    mocks.loadRecentConversations.mockImplementation(async (limit: number) => {
      const nextList = mocks.allRecentConversations.slice(0, limit)
      mocks.recentConversationsRef!.value = nextList
    })

    const wrapper = mountSidebar()
    await flushPromises()

    expect(mocks.loadRecentConversations).toHaveBeenCalledWith(20)

    const list = wrapper.get('.sidebar-scroll')
    Object.defineProperty(list.element, 'scrollTop', {
      value: 200,
      writable: true,
      configurable: true,
    })
    Object.defineProperty(list.element, 'clientHeight', {
      value: 200,
      configurable: true,
    })
    Object.defineProperty(list.element, 'scrollHeight', {
      value: 380,
      configurable: true,
    })

    await list.trigger('scroll')
    await flushPromises()

    expect(mocks.loadRecentConversations).toHaveBeenCalledWith(40)
    // 分组默认只展示 5 条，但分组计数应反映已加载的全部会话
    expect(wrapper.text()).toContain('40 条')

    await list.trigger('scroll')
    await flushPromises()

    Object.defineProperty(list.element, 'scrollTop', {
      value: 120,
      writable: true,
      configurable: true,
    })
    await list.trigger('scroll')
    await flushPromises()

    Object.defineProperty(list.element, 'scrollTop', {
      value: 200,
      writable: true,
      configurable: true,
    })
    await list.trigger('scroll')
    await flushPromises()

    expect(mocks.loadRecentConversations).toHaveBeenCalledWith(60)
    expect(wrapper.text()).toContain('60 条')
    expect(mocks.loadRecentConversations).toHaveBeenCalledTimes(3)

    await list.trigger('scroll')
    await flushPromises()

    expect(mocks.loadRecentConversations).toHaveBeenCalledTimes(3)
    expect(mocks.loadRecentConversations).not.toHaveBeenCalledWith(80)
  })

  describe('recent conversation date groups', () => {
    const atDay = (daysAgo: number, hour = 10) => {
      const date = new Date()
      date.setDate(date.getDate() - daysAgo)
      date.setHours(hour, 0, 0, 0)
      return Math.floor(date.getTime() / 1000)
    }
    const conversation = (index: number, latest_message_at: number) => ({
      id: `conversation-${index}`,
      name: `Conversation ${index}`,
      source_type: 'assistant_agent',
      app_id: '',
      message_id: `message-${index}`,
      latest_message_at,
    })

    it('groups by date and puts the most recently active conversation first', async () => {
      mocks.recentConversationsRef!.value = [
        conversation(1, atDay(10)),
        conversation(2, atDay(0, 8)),
        conversation(3, atDay(1)),
        conversation(4, atDay(0, 16)),
      ]

      const wrapper = mountSidebar()
      await flushPromises()

      const groupKeys = wrapper
        .findAll('[data-testid="sidebar-conversation-group"]')
        .map((header) => header.attributes('data-group-key'))
      expect(groupKeys).toEqual(['today', 'yesterday', 'earlier'])

      const rowIds = wrapper
        .findAll('[data-testid="sidebar-conversation-row"]')
        .map((row) => row.attributes('data-conversation-id'))
      expect(rowIds).toEqual(['conversation-4', 'conversation-2', 'conversation-3', 'conversation-1'])
    })

    it('collapses and expands a date group by clicking its header', async () => {
      mocks.recentConversationsRef!.value = [
        conversation(1, atDay(0, 8)),
        conversation(2, atDay(1)),
      ]

      const wrapper = mountSidebar()
      await flushPromises()

      const todayHeader = wrapper
        .findAll('[data-testid="sidebar-conversation-group"]')
        .find((header) => header.attributes('data-group-key') === 'today')!
      expect(todayHeader.attributes('aria-expanded')).toBe('true')

      await todayHeader.trigger('click')
      await flushPromises()

      expect(todayHeader.attributes('aria-expanded')).toBe('false')
      expect(wrapper.findAll('[data-testid="sidebar-conversation-row"]')).toHaveLength(1)
      expect(wrapper.text()).not.toContain('Conversation 1')
      expect(wrapper.text()).toContain('Conversation 2')

      await todayHeader.trigger('click')
      await flushPromises()

      expect(wrapper.findAll('[data-testid="sidebar-conversation-row"]')).toHaveLength(2)
    })

    it('shows five rows per group by default and expands/collapses the rest', async () => {
      const startOfToday = new Date()
      startOfToday.setHours(0, 0, 0, 0)
      mocks.recentConversationsRef!.value = Array.from({ length: 7 }, (_item, index) =>
        conversation(index + 1, Math.floor(startOfToday.getTime() / 1000) + index * 60),
      )

      const wrapper = mountSidebar()
      await flushPromises()

      expect(wrapper.findAll('[data-testid="sidebar-conversation-row"]')).toHaveLength(5)

      await wrapper.get('[data-testid="sidebar-conversation-group-more-today"]').trigger('click')
      await flushPromises()

      expect(wrapper.findAll('[data-testid="sidebar-conversation-row"]')).toHaveLength(7)

      await wrapper.get('[data-testid="sidebar-conversation-group-less-today"]').trigger('click')
      await flushPromises()

      expect(wrapper.findAll('[data-testid="sidebar-conversation-row"]')).toHaveLength(5)
    })
  })

  describe('recent conversation batch management', () => {
    const buildConversations = (count: number) => {
      const now = Math.floor(Date.now() / 1000)
      return Array.from({ length: count }, (_item, index) => ({
        id: `conversation-${index + 1}`,
        name: `Conversation ${index + 1}`,
        source_type: 'assistant_agent',
        app_id: '',
        message_id: `message-${index + 1}`,
        latest_message_at: now - index,
      }))
    }

    it('selects multiple conversations and deletes them in one batch', async () => {
      mocks.recentConversationsRef!.value = buildConversations(3)
      mocks.batchDeleteConversations.mockResolvedValue({
        data: { deleted_count: 3, failed_ids: [] },
      })

      const wrapper = mountSidebar()
      await flushPromises()

      await wrapper.get('[data-testid="sidebar-batch-manage-toggle"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="sidebar-batch-toolbar"]').exists()).toBe(true)

      // 管理模式下点行 = 选中，而不是跳转会话
      await wrapper.findAll('[data-testid="sidebar-conversation-row"]')[0].trigger('click')
      await flushPromises()
      expect(mocks.routerPush).not.toHaveBeenCalled()
      expect(wrapper.text()).toContain('已选 1 个')

      await wrapper.get('[data-testid="sidebar-batch-select-all"]').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('已选 3 个')

      await wrapper.get('[data-testid="sidebar-batch-delete"]').trigger('click')
      await flushPromises()
      expect(wrapper.get('[data-testid="batch-confirm-first"]').attributes('data-visible')).toBe('true')
      // 第一次确认只进入下一步，不能直接删除
      expect(mocks.batchDeleteConversations).not.toHaveBeenCalled()

      await wrapper.get('[data-testid="batch-confirm-first"] .confirm-ok').trigger('click')
      await flushPromises()

      const finalConfirm = wrapper.get('[data-testid="batch-confirm-final"]')
      expect(finalConfirm.attributes('data-visible')).toBe('true')
      expect(finalConfirm.text()).toContain('Conversation 1')
      expect(finalConfirm.text()).toContain('Conversation 3')

      await finalConfirm.get('.confirm-ok').trigger('click')
      await flushPromises()

      expect(mocks.batchDeleteConversations).toHaveBeenCalledWith([
        'conversation-1',
        'conversation-2',
        'conversation-3',
      ])
      // 删除成功后退出管理模式并刷新列表
      expect(wrapper.find('[data-testid="sidebar-batch-toolbar"]').exists()).toBe(false)
      expect(mocks.loadRecentConversations).toHaveBeenCalled()
    })

    it('keeps the delete action disabled when nothing is selected and clears selection on exit', async () => {
      mocks.recentConversationsRef!.value = buildConversations(2)

      const wrapper = mountSidebar()
      await flushPromises()

      await wrapper.get('[data-testid="sidebar-batch-manage-toggle"]').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('已选 0 个')

      await wrapper.findAll('[data-testid="sidebar-conversation-row"]')[0].trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('已选 1 个')

      await wrapper.get('[data-testid="sidebar-batch-manage-toggle"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="sidebar-batch-toolbar"]').exists()).toBe(false)

      // 再次进入时选择已清空
      await wrapper.get('[data-testid="sidebar-batch-manage-toggle"]').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('已选 0 个')
      expect(mocks.batchDeleteConversations).not.toHaveBeenCalled()
    })
  })
})
