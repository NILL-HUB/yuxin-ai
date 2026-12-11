<script setup lang="ts">
import type { RecentConversation, ScheduleGroup } from '@/shared/models/conversation'
import {
  useBatchDeleteConversations,
  useDeleteConversation,
  useGetRecentConversations,
} from '@/shared/hooks/use-conversation'
import { useCredentialStore } from '@/shared/stores/credential'
import { isCredentialLoggedIn } from '@/shared/utils/auth'
import UpdateConversationNameModal from '@/user/layouts/components/UpdateConversationNameModal.vue'
import UserRecycleBinDeleteModal from '@/user/components/recycle-bin/UserRecycleBinDeleteModal.vue'
import ScheduleGroupList from '@/shared/components/chat/ScheduleGroupList.vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppConfirmModal from '@/shared/components/AppConfirmModal.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { getScheduleGroups } from '@/shared/services/conversation'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { buildHomeNewConversationQuery } from '@/user/views/pages/home-new-conversation'
import { useApprovalsLive } from '@/shared/hooks/use-approvals-live'
import { displayConversationName } from '@/shared/utils/conversation-display'
import {
  groupConversationsByDate,
  type ConversationDateGroupKey,
} from '@/shared/utils/conversation-date-groups'

interface Props {
  collapsed?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  collapsed: false,
})
const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const credentialStore = useCredentialStore()
const isLoggedIn = computed(() => isCredentialLoggedIn(credentialStore.credential))
// 审批中心角标：待确认审批 + 小钰未读动态（与移动端同一口径，见共享 hook）。
// 侧栏不再自己建 WebSocket / 轮询，统一由 useApprovalsLive 驱动。
const {
  attentionTotal,
  start: startApprovalsLive,
  stop: stopApprovalsLive,
  refreshAll: refreshApprovalsLive,
  reset: resetApprovalsLive,
} = useApprovalsLive()
const selectedConversationId = computed(() => String(route.query.conversation_id || '').trim())
const isNewConversationRoute = computed(() => route.path === '/home' && !selectedConversationId.value)
const currentAppId = computed(() => {
  if (!route.path.startsWith('/space/apps/')) return ''
  return String(route.params?.app_id || '').trim()
})
type SidebarNavItem = {
  key: string
  label: string
  to: string
  icon: string
  active: boolean
}
type SidebarNavSection = {
  key: string
  label: string
  items: SidebarNavItem[]
}
const navSections = computed<SidebarNavSection[]>(() => [
  {
    key: 'workspace',
    label: t('layout.sidebar.workspace'),
    items: [
      {
        key: 'search',
        label: t('layout.sidebar.search'),
        to: '/search',
        icon: 'icon-search',
        active: route.path === '/search',
      },
      {
        key: 'memory',
        label: t('layout.sidebar.memory'),
        to: '/memory',
        icon: 'icon-bookmark',
        active: route.path.startsWith('/memory'),
      },
      {
        key: 'my-knowledge',
        label: t('layout.sidebar.myKnowledge'),
        to: '/my-knowledge',
        icon: 'icon-book',
        active: route.path.startsWith('/my-knowledge'),
      },
      {
        key: 'my-apps',
        label: t('layout.sidebar.myApps'),
        to: '/my-apps',
        icon: 'icon-apps',
        active: route.path.startsWith('/my-apps'),
      },
      {
        key: 'file-center',
        label: t('layout.sidebar.fileCenter'),
        to: '/files',
        icon: 'icon-folder',
        active: route.path.startsWith('/files'),
      },
      {
        key: 'recycle-bin',
        label: t('layout.sidebar.recycleBin'),
        to: '/recycle-bin',
        icon: 'icon-delete',
        active: route.path.startsWith('/recycle-bin'),
      },
      {
        key: 'approvals',
        label: t('layout.sidebar.approvals'),
        to: '/approvals',
        icon: 'icon-check-circle',
        active: route.path.startsWith('/approvals'),
      },
    ],
  },
  {
    key: 'services',
    label: t('layout.sidebar.services'),
    items: [
      {
        key: 'schedules',
        label: t('layout.sidebar.schedules'),
        to: '/schedules',
        icon: 'icon-schedule',
        active: route.path.startsWith('/schedules'),
      },
      {
        key: 'membership',
        label: t('layout.sidebar.membership'),
        to: '/membership',
        icon: 'icon-user',
        active: route.path.startsWith('/membership'),
      },
      {
        key: 'store',
        label: t('layout.sidebar.store'),
        to: '/store/public-apps',
        icon: 'icon-apps',
        active: route.path.startsWith('/store'),
      },
    ],
  },
])

const navItemClass = (item: SidebarNavItem) => {
  const base = 'group relative flex h-9 items-center rounded-[var(--aicss-radius)] text-sm transition-all duration-200 shrink-0'
  const size = props.collapsed ? 'justify-center w-9' : 'gap-2.5 px-2.5'
  const state = item.active
    ? 'bg-brand-soft text-brand-text'
    : 'text-muted hover:bg-surface-2 hover:text-text'
  return `${base} ${size} ${state}`
}

// 新建会话是「入口」不是「选中项」：只有真正停在新会话页时才用实心高亮，
// 其余页面保持浅色 CTA（此前始终实心，看起来像一直处于选中态）。
const newConversationButtonClass = computed(() => {
  const base =
    'group relative flex h-10 items-center rounded-[var(--aicss-radius)] transition-all duration-200 shrink-0'
  const size = props.collapsed ? 'justify-center w-9' : 'gap-2.5 px-2.5'
  const state = isNewConversationRoute.value
    ? 'bg-brand text-white ring-2 ring-brand-soft shadow-[var(--aicss-shadow-card)]'
    : 'bg-brand-soft text-brand-text hover:bg-brand/10'
  return `${base} ${size} ${state}`
})

const {
  loading: getRecentConversationsLoading,
  conversations: recentConversations,
  loadRecentConversations: loadRecentConversationsHook,
} = useGetRecentConversations()
const {
  deleteTarget: conversationDeleteTarget,
  deleteLoading: conversationDeleteLoading,
  handleDeleteConversation,
  confirmDeleteConversation,
} = useDeleteConversation()
const updateConversationNameVisible = ref(false)
const updateConversationNameId = ref('')
const updateConversationName = ref('')
const DEFAULT_RECENT_CONVERSATIONS_LIMIT = 20
const RECENT_CONVERSATIONS_LOAD_STEP = 20
const MAX_RECENT_CONVERSATIONS_LIMIT = 1000
const recentConversationsLimit = ref(DEFAULT_RECENT_CONVERSATIONS_LIMIT)
const hasMoreRecentConversations = ref(true)
const recentConversationsBottomLocked = ref(false)

// 定时任务：按任务聚合的卡片（后端 `/conversations/schedule-groups`）。
// 这些会话不再逐条出现在最近列表里，改由本列表以任务为单位展示。
const scheduleGroups = ref<ScheduleGroup[]>([])

const loadScheduleGroups = async () => {
  if (!isLoggedIn.value) {
    scheduleGroups.value = []
    return
  }
  try {
    const resp = await getScheduleGroups()
    scheduleGroups.value = resp.data || []
  } catch (error) {
    // 聚合卡是增强项：失败时不影响会话列表本身，仅记日志
    scheduleGroups.value = []
    console.error('Failed to load schedule groups:', error)
  }
}

/** 点某次执行 → 进入该会话（可读历史、继续对话） */
const openScheduleRun = async (conversationId: string) => {
  if (!conversationId) return
  await router.push({ path: '/home', query: { conversation_id: conversationId } })
}

// 2.定义加载最近会话列表函数
const loadRecentConversations = async (reset = false) => {
  if (!isLoggedIn.value) {
    recentConversations.value = []
    recentConversationsLimit.value = DEFAULT_RECENT_CONVERSATIONS_LIMIT
    hasMoreRecentConversations.value = true
    recentConversationsBottomLocked.value = false
    return
  }

  if (reset) {
    recentConversationsLimit.value = DEFAULT_RECENT_CONVERSATIONS_LIMIT
    hasMoreRecentConversations.value = true
    recentConversationsBottomLocked.value = false
  }

  const limit = Math.min(recentConversationsLimit.value, MAX_RECENT_CONVERSATIONS_LIMIT)
  recentConversationsLimit.value = limit
  await loadRecentConversationsHook(limit)
  hasMoreRecentConversations.value =
    limit < MAX_RECENT_CONVERSATIONS_LIMIT && recentConversations.value.length >= limit
  if (!hasMoreRecentConversations.value) {
    recentConversationsBottomLocked.value = false
  }
}

const loadMoreRecentConversations = async () => {
  if (
    getRecentConversationsLoading.value ||
    !hasMoreRecentConversations.value ||
    recentConversationsBottomLocked.value
  ) {
    return
  }
  recentConversationsBottomLocked.value = true
  const previousLimit = recentConversationsLimit.value
  const nextLimit = Math.min(
    previousLimit + RECENT_CONVERSATIONS_LOAD_STEP,
    MAX_RECENT_CONVERSATIONS_LIMIT,
  )
  if (nextLimit === recentConversationsLimit.value) {
    hasMoreRecentConversations.value = false
    recentConversationsBottomLocked.value = false
    return
  }
  recentConversationsLimit.value = nextLimit
  try {
    await loadRecentConversations(false)
    if (!hasMoreRecentConversations.value) {
      recentConversationsBottomLocked.value = false
    }
  } catch (error) {
    recentConversationsLimit.value = previousLimit
    recentConversationsBottomLocked.value = false
    console.error('Failed to load more recent conversations:', error)
  }
}

/** 每个日期分组默认最多展示的会话数；其余通过「展开更多」查看，避免列表无限堆叠 */
const VISIBLE_CONVERSATIONS_PER_GROUP = 5
/** 被用户折叠（隐藏条目）的日期分组 */
const collapsedConversationGroupKeys = ref<Set<ConversationDateGroupKey>>(new Set())
/** 被用户展开（显示组内全部已加载条目）的日期分组 */
const expandedConversationGroupKeys = ref<Set<ConversationDateGroupKey>>(new Set())

// 日期分组：组间与组内均按最近活跃倒序（`groupConversationsByDate` 单一权威）
const conversationGroups = computed(() => {
  return groupConversationsByDate(recentConversations.value).map((group) => {
    const collapsed = collapsedConversationGroupKeys.value.has(group.key)
    const expanded = expandedConversationGroupKeys.value.has(group.key)
    const visibleCount = expanded ? group.items.length : VISIBLE_CONVERSATIONS_PER_GROUP
    return {
      key: group.key,
      label: t(`layout.sidebar.conversationGroups.${group.key}`),
      collapsed,
      total: group.items.length,
      items: collapsed ? [] : group.items.slice(0, visibleCount),
      hiddenCount: collapsed ? 0 : Math.max(0, group.items.length - visibleCount),
      expanded,
    }
  })
})

const toggleConversationGroupCollapsed = (key: ConversationDateGroupKey) => {
  const next = new Set(collapsedConversationGroupKeys.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  collapsedConversationGroupKeys.value = next
}

const expandConversationGroupItems = (key: ConversationDateGroupKey) => {
  const next = new Set(expandedConversationGroupKeys.value)
  next.add(key)
  expandedConversationGroupKeys.value = next
}

const collapseConversationGroupItems = (key: ConversationDateGroupKey) => {
  const next = new Set(expandedConversationGroupKeys.value)
  next.delete(key)
  expandedConversationGroupKeys.value = next
}

// 批量管理：多选会话后一次删除（软删除 + 入回收站，7 天内可恢复）。
// 选择范围以**当前渲染出的行**为准（被折叠/「展开更多」隐藏的会话不参与全选），
// 避免用户删掉自己没看见的会话。
const batchManageMode = ref(false)
const selectedConversationIds = ref<Set<string>>(new Set())
/**
 * 批量删除的两步确认：0=关闭，1=第一次确认（范围 + 回收站规则），
 * 2=第二次确认（列出将被删除的具体会话名，避免误删）。
 */
const batchDeleteStep = ref<0 | 1 | 2>(0)
const { loading: batchDeleteLoading, handleBatchDeleteConversations } = useBatchDeleteConversations()

const selectedConversationCount = computed(() => selectedConversationIds.value.size)
const renderedConversations = computed(() => conversationGroups.value.flatMap((group) => group.items))
/** 第二步确认里展示的会话名（按列表当前顺序；最多直接列 50 个，更多由容器滚动） */
const selectedConversationNames = computed(() =>
  recentConversations.value
    .filter((conversation) => selectedConversationIds.value.has(conversation.id))
    .map((conversation) => displayConversationName(conversation.name, t)),
)
const allRenderedSelected = computed(
  () =>
    renderedConversations.value.length > 0 &&
    renderedConversations.value.every((conversation) => selectedConversationIds.value.has(conversation.id)),
)

const enterBatchManage = () => {
  batchManageMode.value = true
  selectedConversationIds.value = new Set()
}

const exitBatchManage = () => {
  batchManageMode.value = false
  selectedConversationIds.value = new Set()
  batchDeleteStep.value = 0
}

const isConversationSelected = (conversationId: string) =>
  selectedConversationIds.value.has(conversationId)

const toggleConversationSelected = (conversationId: string) => {
  if (!conversationId) return
  const next = new Set(selectedConversationIds.value)
  if (next.has(conversationId)) next.delete(conversationId)
  else next.add(conversationId)
  selectedConversationIds.value = next
}

const toggleSelectAllRendered = () => {
  const next = new Set(selectedConversationIds.value)
  if (allRenderedSelected.value) {
    renderedConversations.value.forEach((conversation) => next.delete(conversation.id))
  } else {
    renderedConversations.value.forEach((conversation) => next.add(conversation.id))
  }
  selectedConversationIds.value = next
}

const openBatchDeleteConfirm = () => {
  if (!selectedConversationCount.value) return
  batchDeleteStep.value = 1
}

/** 第一次确认 → 进入列出具体会话名的最终确认 */
const goToBatchDeleteFinalConfirm = () => {
  if (!selectedConversationCount.value) return
  batchDeleteStep.value = 2
}

const confirmBatchDelete = async () => {
  const conversationIds = [...selectedConversationIds.value]
  if (!conversationIds.length) return
  // 当前打开的会话也在选中项里时，删除后回到新会话页，避免停在已删除会话
  const deletingCurrentConversation =
    !!selectedConversationId.value && conversationIds.includes(selectedConversationId.value)
  try {
    const resp = await handleBatchDeleteConversations(conversationIds)
    const deletedCount = Number(resp?.data?.deleted_count || 0)
    const failedCount = resp?.data?.failed_ids?.length || 0
    if (failedCount > 0) {
      Message.warning(
        t('layout.sidebar.batchManage.deletePartial', { count: deletedCount, failed: failedCount }),
      )
    } else {
      Message.success(t('layout.sidebar.batchManage.deleteSuccess', { count: deletedCount }))
    }
    exitBatchManage()
    if (deletingCurrentConversation) {
      await router.replace({ path: '/home' })
    }
    await loadRecentConversations()
  } catch (error) {
    // 请求错误已由 request 统一提示；保留选择与弹窗，方便用户重试
    console.error('Failed to batch delete conversations:', error)
  }
}

const onConversationRowClick = (conversation: RecentConversation) => {
  if (batchManageMode.value) {
    toggleConversationSelected(conversation.id)
    return
  }
  void changeConversation(conversation)
}

// 3.定义会话点击切换函数
const changeConversation = async (conversation: RecentConversation) => {
  if (!conversation.id) return

  // 定时任务会话已不再逐条出现在本列表（后端改为按任务聚合，见 ScheduleGroupCard），
  // 故此处不再需要 schedule 分支。

  if (conversation.source_type === 'assistant_agent') {
    await router.push({
      path: '/home',
      query: {
        conversation_id: conversation.id,
        ...(conversation.desktop_device_id
          ? { device_id: conversation.desktop_device_id }
          : {}),
      },
    })
    return
  }

  if (conversation.source_type === 'public_app' && conversation.app_id) {
    await router.push({
      path: `/store/public-apps/${conversation.app_id}/preview`,
      query: {
        conversation_id: conversation.id,
        message_id: conversation.message_id,
      },
    })
    return
  }

  if (conversation.source_type === 'app_debugger' && conversation.app_id) {
    // 调试会话的上下文属于「应用编排」，不在会话列表里直接打开
    // （原文案误用了定时任务的提示语，场景不符）
    Message.info(t('chat.debugConversationNotOpenable'))
    return
  }
}

const handleNewConversationNavigation = async () => {
  if (!isLoggedIn.value) {
    await router.push('/home')
    return
  }

  await router.push({
    path: '/home',
    query: buildHomeNewConversationQuery(),
  })
}

const isConversationActive = (conversation: RecentConversation) => {
  const currentConversationId = selectedConversationId.value
  if (!currentConversationId) return false
  if (currentConversationId !== conversation.id) return false

  if (route.path.startsWith('/home')) {
    return conversation.source_type === 'assistant_agent'
  }

  if (currentAppId.value) {
    return conversation.source_type === 'app_debugger' && conversation.app_id === currentAppId.value
  }

  if (route.path.startsWith('/store/public-apps/')) {
    return (
      conversation.source_type === 'public_app' &&
      conversation.app_id === String(route.params?.app_id || '').trim()
    )
  }

  return false
}

// 4.定义打开重命名会话弹窗函数
const openUpdateNameModal = (conversation: RecentConversation) => {
  updateConversationNameId.value = conversation.id
  updateConversationName.value = conversation.name
  updateConversationNameVisible.value = true
}

// 5.定义重命名成功回调函数
const updateConversationNameSuccess = (conversation_id: string, name: string) => {
  const idx = recentConversations.value.findIndex((item) => item.id === conversation_id)
  if (idx !== -1) {
    recentConversations.value[idx].name = name
  }
}

// 6.定义删除会话函数
const deleteRecentConversation = (conversation: RecentConversation) => {
  handleDeleteConversation(
    conversation.id,
    async () => {
      recentConversations.value = recentConversations.value.filter(
        (item) => item.id !== conversation.id,
      )

      if (selectedConversationId.value === conversation.id) {
        if (conversation.source_type === 'assistant_agent') {
          await router.replace({ path: '/home' })
        } else if (conversation.source_type === 'public_app' && conversation.app_id) {
          await router.replace({ path: `/store/public-apps/${conversation.app_id}/preview` })
        } else if (conversation.source_type === 'app_debugger' && conversation.app_id) {
          await router.replace({ path: '/home' })
        }
      }
      await loadRecentConversations()
    },
    conversation.name,
  )
}

const handleRecentConversationsRefresh = () => {
  void loadRecentConversations()
  void loadScheduleGroups()
}

const handleRecentConversationsScroll = (event: Event) => {
  const target = event.target as HTMLElement | null
  if (!target) return
  const reachedBottom = target.scrollTop + target.clientHeight >= target.scrollHeight - 12
  if (!reachedBottom) {
    recentConversationsBottomLocked.value = false
    return
  }
  void loadMoreRecentConversations()
}

/** 统一滚动容器：仅展开态下滚到底时加载更多最近对话 */
const onSidebarScroll = (event: Event) => {
  if (props.collapsed) return
  if (!isLoggedIn.value) return
  handleRecentConversationsScroll(event)
}

// 处理最近对话按钮 hover
const handleRecentConversationsHover = (event: MouseEvent) => {
  const target = event.currentTarget as HTMLElement
  const rect = target.getBoundingClientRect()

  // 触发全局事件，传递按钮位置和数据
  window.dispatchEvent(
    new CustomEvent('recent-conversations:show', {
      detail: {
        conversations: recentConversations.value,
        loading: getRecentConversationsLoading.value,
        triggerRect: {
          top: rect.top,
          left: rect.left,
          right: rect.right,
          bottom: rect.bottom,
          width: rect.width,
          height: rect.height,
        },
      },
    }),
  )
}

const handleRecentConversationsLeave = () => {
  // 按钮离开时不立即隐藏，让 Popover 自己决定
}

watch(
  () => isLoggedIn.value,
  async (loggedIn) => {
    if (!loggedIn) {
      recentConversations.value = []
      recentConversationsLimit.value = DEFAULT_RECENT_CONVERSATIONS_LIMIT
      hasMoreRecentConversations.value = true
      recentConversationsBottomLocked.value = false
      // 账号切换/退出后清空会话列表的折叠与展开状态，避免把上一个账号的浏览意图带过来
      collapsedConversationGroupKeys.value = new Set()
      expandedConversationGroupKeys.value = new Set()
      batchManageMode.value = false
      selectedConversationIds.value = new Set()
      batchDeleteStep.value = 0
      resetApprovalsLive()
      return
    }
    // 审批中心实时态（待确认数 + 小钰未读，内部幂等）先启动：
    // 它独立于「最近会话列表」，列表请求失败也不能把角标一起拖死。
    startApprovalsLive()
    await loadRecentConversations(true)
  },
  { immediate: true },
)

// 进入审批页会标记已读，回来时以服务端为准校正角标，避免本地计数漂移。
watch(
  () => route.path,
  (path) => {
    if (path.startsWith('/approvals') && isLoggedIn.value) {
      void refreshApprovalsLive()
    }
  },
)

onMounted(() => {
  if (typeof window === 'undefined') return
  window.addEventListener('recent-conversations:refresh', handleRecentConversationsRefresh)
  // 首次加载定时任务聚合卡（与最近会话并行，互不阻塞）
  void loadScheduleGroups()
})

onUnmounted(() => {
  if (typeof window === 'undefined') return
  stopApprovalsLive()
  window.removeEventListener('recent-conversations:refresh', handleRecentConversationsRefresh)
})
</script>

<template>
  <!-- 整个侧边栏内容（菜单 + 最近对话）统一放进一个滚动容器，
       展开与收起状态均支持下滑查看全部内容，不与底部账号卡互相挤压 -->
  <div
    class="sidebar-scroll h-full min-h-0 w-full overflow-y-auto"
    :class="{ 'px-1': props.collapsed }"
    @scroll.passive="onSidebarScroll"
  >
    <!-- 新建对话按钮 -->
    <div
      :class="`flex flex-col shrink-0 ${props.collapsed ? 'items-center' : ''}`"
    >
      <button
        type="button"
        data-testid="sidebar-new-conversation"
        :class="newConversationButtonClass"
        :title="t('layout.sidebar.newConversation')"
        @click="handleNewConversationNavigation"
      >
        <span
          class="grid h-6 w-6 place-items-center rounded-[var(--aicss-radius)]"
          :class="isNewConversationRoute ? 'bg-white/15' : 'bg-brand/10'"
        >
          <icon-plus class="shrink-0 w-4 h-4" />
        </span>
        <span v-if="!props.collapsed" class="truncate text-sm font-medium">
          {{ $t('layout.sidebar.newConversation') }}
        </span>
      </button>

      <template v-for="section in navSections" :key="section.key">
        <div
          v-if="!props.collapsed"
          class="mt-3 px-2.5 text-[11px] font-semibold tracking-wide text-subtle"
        >
          {{ section.label }}
        </div>
        <div :class="`flex flex-col gap-0.5 ${props.collapsed ? 'items-center mt-2' : 'mt-1'}`">
          <router-link
            v-for="item in section.items"
            :key="item.key"
            :to="item.to"
            :class="navItemClass(item)"
            :title="item.label"
          >
            <!-- 收起态：图标 + 数字角标（自绘，不使用 Arco Badge 的 dot：
                 它在窄栏里会渲染成异常角标；数量口径与展开态一致） -->
            <span
              v-if="item.key === 'approvals' && props.collapsed"
              class="relative flex shrink-0 items-center justify-center"
            >
              <component :is="item.icon" class="shrink-0 w-4 h-4" />
              <span
                v-if="attentionTotal > 0"
                data-testid="sidebar-approvals-badge"
                class="absolute -right-2 -top-2 flex h-4 min-w-4 items-center justify-center rounded-full bg-brand px-1 text-[10px] font-semibold leading-none text-white"
              >
                {{ attentionTotal > 99 ? '99+' : attentionTotal }}
              </span>
            </span>
            <component v-else :is="item.icon" class="shrink-0 w-4 h-4" />
            <span v-if="!props.collapsed" class="truncate text-sm">
              {{ item.label }}
            </span>
            <span
              v-if="!props.collapsed && item.key === 'approvals' && attentionTotal > 0"
              class="ml-auto shrink-0"
            >
              <AppTag variant="danger" size="small">
                {{ attentionTotal > 99 ? '99+' : attentionTotal }}
              </AppTag>
            </span>
          </router-link>
        </div>
      </template>
    </div>

    <!-- 最近对话区域 -->
    <div v-if="isLoggedIn" class="flex flex-col">
      <!-- 展开态：标题 + 列表 -->
      <template v-if="!props.collapsed">
        <!-- 定时任务：按任务聚合为卡片（展开日期 → 点某次执行进会话）。
             自带可折叠标题与默认限量，三处入口（侧边栏/弹窗/搜索页）共用同一列表组件。 -->
        <div v-if="scheduleGroups.length" class="mt-4 pt-2 border-t border-border-c">
          <schedule-group-list
            :groups="scheduleGroups"
            dense
            show-header
            @open-conversation="openScheduleRun"
          />
        </div>

        <div class="mt-4 pt-3 flex items-center gap-1.5 px-1 mb-1 shrink-0 border-t border-border-c">
          <icon-history class="w-3.5 h-3.5 text-subtle shrink-0" />
          <div class="text-xs font-semibold tracking-wide text-subtle">
            {{ $t('layout.sidebar.recentConversations') }}
          </div>
          <div class="flex-1 h-px bg-surface-2"></div>
          <button
            v-if="recentConversations.length > 0"
            type="button"
            data-testid="sidebar-batch-manage-toggle"
            class="shrink-0 text-[11px] text-subtle transition-colors hover:text-brand-text"
            @click="batchManageMode ? exitBatchManage() : enterBatchManage()"
          >
            {{
              batchManageMode
                ? $t('layout.sidebar.batchManage.exit')
                : $t('layout.sidebar.batchManage.entry')
            }}
          </button>
        </div>

        <!-- 批量管理操作条：吸顶显示，滚动列表时仍可随时删除/退出 -->
        <div
          v-if="batchManageMode"
          data-testid="sidebar-batch-toolbar"
          class="sticky top-0 z-10 mb-1 flex items-center gap-2 rounded-[var(--aicss-radius)] border border-border-c bg-surface px-2 py-1"
        >
          <a-checkbox
            data-testid="sidebar-batch-select-all"
            :model-value="allRenderedSelected"
            :disabled="renderedConversations.length === 0"
            @click.stop="toggleSelectAllRendered"
          >
            {{ $t('layout.sidebar.batchManage.selectAll') }}
          </a-checkbox>
          <span class="text-[11px] text-muted">
            {{ $t('layout.sidebar.batchManage.selected', { count: selectedConversationCount }) }}
          </span>
          <span class="flex-1"></span>
          <app-button
            variant="danger"
            size="mini"
            :disabled="selectedConversationCount === 0"
            :loading="batchDeleteLoading"
            data-testid="sidebar-batch-delete"
            @click="openBatchDeleteConfirm"
          >
            {{ $t('layout.sidebar.batchManage.delete') }}
          </app-button>
        </div>

        <div v-if="recentConversations.length === 0" class="text-xs text-subtle px-2 py-1">
          {{ $t('layout.sidebar.noRecentConversations') }}
        </div>
        <!-- 日期分组：每个分组可折叠；组内默认只展示最近 5 条，避免列表无限堆叠 -->
        <div v-else class="flex flex-col gap-1 pb-2">
          <div
            v-for="group in conversationGroups"
            :key="group.key"
            class="flex flex-col"
          >
            <button
              type="button"
              data-testid="sidebar-conversation-group"
              :data-group-key="group.key"
              class="flex h-7 items-center gap-1.5 rounded-[var(--aicss-radius)] px-1 text-[11px] font-semibold tracking-wide text-subtle transition-colors hover:bg-surface-2 hover:text-text"
              :aria-expanded="!group.collapsed"
              @click="toggleConversationGroupCollapsed(group.key)"
            >
              <icon-down
                class="h-3 w-3 shrink-0 transition-transform duration-200"
                :class="group.collapsed ? '-rotate-90' : ''"
              />
              <span class="truncate">{{ group.label }}</span>
              <span class="ml-auto shrink-0 font-normal">
                {{ $t('layout.sidebar.conversationGroups.count', { count: group.total }) }}
              </span>
            </button>
            <div v-if="!group.collapsed" class="flex flex-col gap-0.5">
              <div
                v-for="conversation in group.items"
                :key="conversation.id"
                data-testid="sidebar-conversation-row"
                :data-conversation-id="conversation.id"
                :class="`group flex items-center gap-1 h-8 leading-8 pl-2 pr-1 text-text-2 rounded-[var(--aicss-radius)] cursor-pointer ${isConversationActive(conversation) || (batchManageMode && isConversationSelected(conversation.id)) ? 'bg-brand-soft !text-brand-text' : ''} hover:bg-brand-soft hover:text-brand-text`"
                @click="() => onConversationRowClick(conversation)"
              >
                <div class="flex-1 min-w-0 flex items-center gap-1.5">
                  <span
                    v-if="batchManageMode"
                    class="flex shrink-0 items-center"
                    @click.stop="toggleConversationSelected(conversation.id)"
                  >
                    <a-checkbox :model-value="isConversationSelected(conversation.id)" />
                  </span>
                  <icon-message
                    v-else-if="conversation.source_type === 'assistant_agent'"
                    class="text-subtle group-hover:text-current shrink-0"
                  />
                  <icon-apps v-else class="text-subtle group-hover:text-current shrink-0" />
                  <div class="flex-1 line-clamp-1 break-all">{{ displayConversationName(conversation.name, t) }}</div>
                </div>
                <a-dropdown v-if="!batchManageMode" position="br">
                  <a-button
                    size="mini"
                    type="text"
                    class="!text-inherit !bg-transparent invisible group-hover:visible"
                    @click.stop
                  >
                    <template #icon>
                      <icon-more />
                    </template>
                  </a-button>
                  <template #content>
                    <a-doption @click.stop="() => openUpdateNameModal(conversation)">
                      <template #icon>
                        <icon-edit />
                      </template>
                      {{ $t('common.actions.rename') }}
                    </a-doption>
                    <a-doption
                      class="text-red-700"
                      @click.stop="() => deleteRecentConversation(conversation)"
                    >
                      <template #icon>
                        <icon-delete />
                      </template>
                      {{ $t('common.actions.deleteConversation') }}
                    </a-doption>
                  </template>
                </a-dropdown>
              </div>
              <button
                v-if="group.hiddenCount > 0"
                type="button"
                class="flex h-7 items-center gap-1.5 rounded-[var(--aicss-radius)] px-2 text-xs text-brand-text transition-colors hover:bg-brand-soft"
                :data-testid="`sidebar-conversation-group-more-${group.key}`"
                @click="expandConversationGroupItems(group.key)"
              >
                <icon-down class="h-3 w-3 shrink-0" />
                {{ $t('layout.sidebar.conversationGroups.showMore', { count: group.hiddenCount }) }}
              </button>
              <button
                v-else-if="group.expanded && group.total > VISIBLE_CONVERSATIONS_PER_GROUP"
                type="button"
                class="flex h-7 items-center gap-1.5 rounded-[var(--aicss-radius)] px-2 text-xs text-subtle transition-colors hover:bg-surface-2 hover:text-text"
                :data-testid="`sidebar-conversation-group-less-${group.key}`"
                @click="collapseConversationGroupItems(group.key)"
              >
                <icon-up class="h-3 w-3 shrink-0" />
                {{ $t('layout.sidebar.conversationGroups.showLess') }}
              </button>
            </div>
          </div>
        </div>
      </template>

      <!-- 收起态：最近对话按钮（仅图标） -->
      <div
        v-else
        class="flex flex-col gap-0.5 items-center px-2 shrink-0 mt-3"
      >
        <!-- 最近对话按钮 -->
        <div
          class="flex items-center justify-center w-7 h-7 rounded-[var(--aicss-radius)] cursor-pointer transition-all duration-200 text-brand-text hover:text-brand-text hover:bg-brand-soft group shrink-0"
          @mouseenter="handleRecentConversationsHover"
          @mouseleave="handleRecentConversationsLeave"
          :title="
            t('layout.sidebar.recentConversationsCount', { count: recentConversations.length })
          "
        >
          <div class="relative w-4 h-4 flex items-center justify-center shrink-0">
            <icon-history class="w-4 h-4 shrink-0" />
            <!-- 数量徽章 - 只在 hover 时显示 -->
            <div
              v-if="recentConversations.length > 0"
              class="absolute -top-2 -right-2 min-w-5 h-5 bg-brand-soft text-brand-text text-xs rounded-full flex items-center justify-center font-bold px-1 opacity-0 group-hover:opacity-100 transition-opacity duration-200 shrink-0"
            >
              {{ recentConversations.length }}
            </div>
          </div>
        </div>
      </div>
    </div>

    <update-conversation-name-modal
      v-model:visible="updateConversationNameVisible"
      :conversation_id="updateConversationNameId"
      :conversation_name="updateConversationName"
      @saved="updateConversationNameSuccess"
    />
    <user-recycle-bin-delete-modal
      :visible="conversationDeleteTarget !== null"
      :title="t('common.actions.deleteConversation')"
      :resource-name="conversationDeleteTarget?.name"
      :loading="conversationDeleteLoading"
      :hint="t('userRecycleBin.deleteHint')"
      @update:visible="(v) => !v && (conversationDeleteTarget = null)"
      @confirm="confirmDeleteConversation"
    />
    <app-confirm-modal
      :visible="batchDeleteStep === 1"
      :title="$t('layout.sidebar.batchManage.deleteTitle')"
      :message="$t('layout.sidebar.batchManage.deleteMessage', { count: selectedConversationCount })"
      :confirm-text="$t('layout.sidebar.batchManage.next')"
      data-testid="batch-confirm-first"
      @update:visible="(v) => !v && (batchDeleteStep = 0)"
      @confirm="goToBatchDeleteFinalConfirm"
    />
    <app-confirm-modal
      :visible="batchDeleteStep === 2"
      :title="$t('layout.sidebar.batchManage.finalTitle')"
      :message="$t('layout.sidebar.batchManage.finalMessage', { count: selectedConversationCount })"
      :confirm-text="$t('layout.sidebar.batchManage.finalConfirm')"
      :loading="batchDeleteLoading"
      data-testid="batch-confirm-final"
      @update:visible="(v) => !v && (batchDeleteStep = 0)"
      @confirm="confirmBatchDelete"
    >
      <!-- 第二次确认列出具体会话名：让用户在真正删除前看到「删的是哪些」 -->
      <ul class="mt-2 max-h-40 overflow-y-auto rounded-[var(--aicss-radius)] border border-border-c bg-surface-2 px-2 py-1">
        <li
          v-for="(name, index) in selectedConversationNames"
          :key="`${name}-${index}`"
          class="truncate text-xs leading-6 text-text-2"
        >
          {{ name }}
        </li>
      </ul>
    </app-confirm-modal>
  </div>
</template>

<style scoped>
/* 导航滚动区：隐藏滚动条 */
.sidebar-scroll {
  -ms-overflow-style: none;
  scrollbar-width: none;
}

.sidebar-scroll::-webkit-scrollbar {
  width: 0;
  height: 0;
}
</style>
