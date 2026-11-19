<script setup lang="ts">
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { XIAOYU_NAME } from '@/shared/config/brand'
import type { RecentConversation, ScheduleGroup } from '@/shared/models/conversation'
import ScheduleGroupList from '@/shared/components/chat/ScheduleGroupList.vue'
import { displayConversationName } from '@/shared/utils/conversation-display'
import { groupConversationsByDate } from '@/shared/utils/conversation-date-groups'
import { getScheduleGroups } from '@/shared/services/conversation'
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'

interface Props {
  conversations: RecentConversation[]
  loading: boolean
}

const props = withDefaults(defineProps<Props>(), {
  conversations: () => [],
  loading: false,
})

const { t } = useI18n()

const router = useRouter()
const isHovering = ref(false)

// 定时任务聚合卡：这些会话不再逐条出现在最近列表里（后端按任务聚合）
const scheduleGroups = ref<ScheduleGroup[]>([])

const loadScheduleGroups = async () => {
  try {
    const resp = await getScheduleGroups()
    scheduleGroups.value = resp.data || []
  } catch (error) {
    scheduleGroups.value = []
    console.error('Failed to load schedule groups:', error)
  }
}

/** 点某次执行 → 进入该会话（可读历史、继续对话） */
const openScheduleRun = (conversationId: string) => {
  if (!conversationId) return
  void router.push({ path: '/home', query: { conversation_id: conversationId } })
  window.dispatchEvent(new CustomEvent('recent-conversations:hide'))
}
let hoverTimeout: ReturnType<typeof setTimeout> | null = null

// 格式化相对时间
const formatRelativeTime = (timestamp: number) => {
  const now = Math.floor(Date.now() / 1000)
  const diff = now - timestamp

  if (diff < 60) return t('layout.sidebar.recentConversationsPopover.justNow')
  if (diff < 3600)
    return t('layout.sidebar.recentConversationsPopover.minutesAgo', { n: Math.floor(diff / 60) })
  if (diff < 86400)
    return t('layout.sidebar.recentConversationsPopover.hoursAgo', { n: Math.floor(diff / 3600) })
  if (diff < 604800)
    return t('layout.sidebar.recentConversationsPopover.daysAgo', { n: Math.floor(diff / 86400) })
  return t('layout.sidebar.recentConversationsPopover.weeksAgo', { n: Math.floor(diff / 604800) })
}

// 获取用户消息预览
const getHumanMessagePreview = (conversation: RecentConversation) => {
  if (!conversation.human_message) return ''
  const message = conversation.human_message
  return message.length > 50 ? `${message.substring(0, 50)}...` : message
}

// 获取AI消息预览
const getAiMessagePreview = (conversation: RecentConversation) => {
  if (!conversation.ai_message) return ''
  const message = conversation.ai_message
  return message.length > 50 ? `${message.substring(0, 50)}...` : message
}

// 注：不再有 schedule 分支 —— 定时任务会话已不再逐条出现在本列表
// （后端按任务聚合，见 ScheduleGroupCard）
const getConversationSourceLabel = (conversation: RecentConversation) => {
  if (conversation.source_type === 'assistant_agent') {
    return conversation.agent_name || XIAOYU_NAME
  }
  return conversation.app_name || t('layout.sidebar.recentConversationsPopover.appFallback')
}

// 日期分组：组内默认只展示最近 5 条，避免弹窗里无限堆叠；其余按需展开
const VISIBLE_CONVERSATIONS_PER_GROUP = 5
const expandedConversationGroupKeys = ref<Set<string>>(new Set())

const conversationGroups = computed(() => {
  return groupConversationsByDate(props.conversations).map((group) => {
    const expanded = expandedConversationGroupKeys.value.has(group.key)
    const visibleCount = expanded ? group.items.length : VISIBLE_CONVERSATIONS_PER_GROUP
    return {
      key: group.key,
      label: t(`layout.sidebar.conversationGroups.${group.key}`),
      total: group.items.length,
      items: group.items.slice(0, visibleCount),
      hiddenCount: Math.max(0, group.items.length - visibleCount),
      expanded,
    }
  })
})

const expandConversationGroup = (key: string) => {
  const next = new Set(expandedConversationGroupKeys.value)
  next.add(key)
  expandedConversationGroupKeys.value = next
}

const collapseConversationGroup = (key: string) => {
  const next = new Set(expandedConversationGroupKeys.value)
  next.delete(key)
  expandedConversationGroupKeys.value = next
}

// 处理鼠标进入
const handleMouseEnter = () => {
  if (hoverTimeout) clearTimeout(hoverTimeout)
  isHovering.value = true
}

// 处理鼠标离开
const handleMouseLeave = () => {
  if (hoverTimeout) clearTimeout(hoverTimeout)
  hoverTimeout = setTimeout(() => {
    isHovering.value = false
    window.dispatchEvent(new CustomEvent('recent-conversations:hide'))
  }, 200)
}

// 处理卡片点击
const handleCardClick = async (conversation: RecentConversation) => {
  if (hoverTimeout) clearTimeout(hoverTimeout)
  if (conversation.source_type === 'assistant_agent') {
    await router.push({
      path: '/home',
      query: { conversation_id: conversation.id },
    })
  } else if (conversation.source_type === 'public_app' && conversation.app_id) {
    await router.push({
      path: `/store/public-apps/${conversation.app_id}/preview`,
      query: {
        conversation_id: conversation.id,
        message_id: conversation.message_id,
      },
    })
  } else if (conversation.source_type === 'app_debugger' && conversation.app_id) {
    Message.info(t('chat.debugConversationNotOpenable'))
  }
  window.dispatchEvent(new CustomEvent('recent-conversations:hide'))
}

// 跳转到历史对话列表
const goToConversationHistory = async () => {
  if (hoverTimeout) clearTimeout(hoverTimeout)
  await router.push('/search')
  window.dispatchEvent(new CustomEvent('recent-conversations:hide'))
}

// 监听按钮离开事件
onMounted(() => {
  // 不需要额外的事件监听，Popover 自己管理状态；只加载定时任务聚合卡
  void loadScheduleGroups()
})

onUnmounted(() => {
  if (hoverTimeout) clearTimeout(hoverTimeout)
})
</script>

<template>
  <!-- 全屏 Popover - 不受侧边栏限制 -->
  <div
    id="recent-conversations-popover"
    class="w-80 max-h-[calc(100vh-24px)] bg-surface rounded-lg shadow-2xl border border-border-c z-[9999] overflow-hidden flex flex-col"
    @mouseenter="handleMouseEnter"
    @mouseleave="handleMouseLeave"
  >
    <!-- 标题栏 -->
    <div class="px-4 py-3 border-b border-border-c bg-surface-2 shrink-0">
      <div class="flex items-center justify-between">
        <div class="text-sm font-bold text-text-2">{{ t('layout.sidebar.recentConversations') }}</div>
        <div class="text-xs text-muted">
          {{ t('layout.sidebar.conversationGroups.count', { count: conversations.length }) }}
        </div>
      </div>
    </div>

    <!-- 加载状态 -->
    <div v-if="loading" class="p-4 shrink-0">
      <a-skeleton :loading="true" animation>
        <a-skeleton-line :rows="3" :line-height="20" :line-spacing="12" />
      </a-skeleton>
    </div>

    <!-- 空状态 -->
    <div v-else-if="conversations.length === 0" class="p-4 text-center text-sm text-muted shrink-0">
      {{ t('layout.sidebar.noRecentConversations') }}
    </div>

    <!-- 对话列表 -->
    <div v-else class="flex-1 min-h-0 overflow-y-auto">
      <!-- 定时任务：按任务聚合为卡片（与侧边栏/搜索页同组件，保证三处一致） -->
      <div v-if="scheduleGroups.length" class="border-b border-border-c px-2 py-2">
        <schedule-group-list
          :groups="scheduleGroups"
          dense
          show-header
          @open-conversation="openScheduleRun"
        />
      </div>

      <!-- 日期分组：与侧边栏同一分组口径（`groupConversationsByDate`），最近活跃在最上面 -->
      <div v-for="group in conversationGroups" :key="group.key" :data-group-key="group.key">
        <div class="flex items-center gap-1.5 px-4 pt-2 pb-1 text-[11px] font-semibold tracking-wide text-subtle">
          <span>{{ group.label }}</span>
          <span class="font-normal">
            {{ t('layout.sidebar.conversationGroups.count', { count: group.total }) }}
          </span>
        </div>

        <div
          v-for="conversation in group.items"
          :key="conversation.id"
          class="px-4 py-3 border-b border-border-c last:border-b-0 hover:bg-brand-soft cursor-pointer transition-colors duration-150"
          @click="handleCardClick(conversation)"
        >
          <!-- 对话头部 -->
          <div class="flex items-start gap-2 mb-2">
            <div class="shrink-0 mt-0.5">
              <icon-message
                v-if="conversation.source_type === 'assistant_agent'"
                class="w-4 h-4 text-muted"
              />
              <icon-apps v-else class="w-4 h-4 text-muted" />
            </div>
            <div class="flex-1 min-w-0">
              <div class="flex items-center gap-1.5">
                <div class="font-medium text-sm text-text truncate">
                  {{ displayConversationName(conversation.name, t) }}
                </div>
              </div>
              <div class="text-xs text-muted mt-0.5">
                {{ getConversationSourceLabel(conversation) }}
              </div>
            </div>
          </div>

          <!-- 消息预览 -->
          <div class="ml-6 space-y-1">
            <!-- 用户消息 -->
            <div v-if="conversation.human_message" class="flex gap-1.5">
              <span class="text-xs font-medium text-muted shrink-0">
                {{ t('layout.sidebar.recentConversationsPopover.userLabel') }}:
              </span>
              <div class="text-xs text-text-2 line-clamp-1 flex-1">
                {{ getHumanMessagePreview(conversation) }}
              </div>
            </div>
            <!-- AI消息 -->
            <div v-if="conversation.ai_message" class="flex gap-1.5">
              <span class="text-xs font-medium text-muted shrink-0">
                {{ t('layout.sidebar.recentConversationsPopover.aiLabel') }}:
              </span>
              <div class="text-xs text-text-2 line-clamp-1 flex-1">
                {{ getAiMessagePreview(conversation) }}
              </div>
            </div>
          </div>

          <!-- 时间戳 -->
          <div class="ml-6 text-xs text-muted mt-1.5">
            {{ formatRelativeTime(conversation.latest_message_at) }}
          </div>
        </div>

        <button
          v-if="group.hiddenCount > 0"
          type="button"
          class="flex w-full items-center gap-1.5 px-4 py-2 text-xs text-brand-text transition-colors hover:bg-brand-soft"
          @click="expandConversationGroup(group.key)"
        >
          <icon-down class="w-3 h-3 shrink-0" />
          {{ t('layout.sidebar.conversationGroups.showMore', { count: group.hiddenCount }) }}
        </button>
        <button
          v-else-if="group.expanded && group.total > VISIBLE_CONVERSATIONS_PER_GROUP"
          type="button"
          class="flex w-full items-center gap-1.5 px-4 py-2 text-xs text-subtle transition-colors hover:bg-surface-2 hover:text-text"
          @click="collapseConversationGroup(group.key)"
        >
          <icon-up class="w-3 h-3 shrink-0" />
          {{ t('layout.sidebar.conversationGroups.showLess') }}
        </button>
      </div>
    </div>

    <!-- 查看全部按钮 - 固定在底部 -->
    <div
      class="px-4 py-3 text-center border-t border-border-c bg-surface-2 hover:bg-border-c cursor-pointer transition-colors duration-150 shrink-0"
      @click="goToConversationHistory"
    >
      <div class="text-sm text-brand-text font-medium">
        {{ t('layout.sidebar.recentConversationsPopover.viewAll') }}
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 自定义滚动条 */
div::-webkit-scrollbar {
  width: 6px;
}

div::-webkit-scrollbar-track {
  background: transparent;
}

div::-webkit-scrollbar-thumb {
  background: var(--aicss-border);
  border-radius: 3px;
}

div::-webkit-scrollbar-thumb:hover {
  background: var(--aicss-subtle);
}
</style>
