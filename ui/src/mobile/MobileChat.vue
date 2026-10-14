<template>
  <div class="m-chat">
    <header class="m-chat__head">
      <button
        v-if="nav === 'drawer'"
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.shell.openNav')"
        @click="openDrawer?.()"
      >
        <icon-menu />
      </button>
      <button type="button" class="m-chat__title" :title="t('mobile.chat.history')" @click="goHistory">
        {{ chatTitle }}
      </button>
      <button
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.chat.history')"
        @click="goHistory"
      >
        <icon-history />
      </button>
      <button
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.chat.newChat')"
        @click="startNew"
      >
        <icon-plus />
      </button>
    </header>

    <div ref="streamEl" class="m-chat__stream">
      <p v-if="historyLoading" class="m-chat__state">{{ t('mobile.common.loading') }}</p>

      <div
        v-for="item in displayMessages"
        :key="item.render_id || item.id"
        class="m-chat__turn"
      >
        <human-message
          v-if="item.query"
          :query="item.query"
          :image_urls="item.image_urls || []"
          :account="accountStore.account"
          :invoke_from="item.invoke_from"
        />
        <ai-message
          :app="ASSISTANT_APP"
          :message_id="item.id"
          :invoke_from="item.invoke_from"
          :agent_thoughts="item.agent_thoughts || []"
          :answer="item.answer || ''"
          :answer_parts="item.answer_parts || []"
          :credits="typeof item.credits === 'number' ? item.credits : -1"
          :artifacts="item.artifacts || []"
          :latency="item.latency || 0"
          :total_token_count="item.total_token_count || 0"
          :loading="Boolean(item.loading)"
          agent_thought_variant="inline"
          :agent_thought_default_visible="false"
          message_class=""
        />
      </div>

      <div v-if="!displayMessages.length && !historyLoading" class="m-chat__empty">
        <icon-message class="m-chat__empty-icon" />
        <p>{{ t('mobile.chat.empty') }}</p>
        <p class="m-chat__empty-hint">
          {{ t('mobile.chat.emptyHint', { place: placeLabel }) }}
        </p>
      </div>
    </div>

    <!-- 执行位置：只读指示，切换在「我的 → 会话」（与列表分区同源） -->
    <div class="m-chat__chiprow">
      <button type="button" class="m-chip" @click="goMine">
        <span class="m-chip__dot" :class="{ 'is-off': place === 'cloud' }" />
        {{ placeLabel }}
        <span class="m-chip__hint">{{ t('mobile.chat.switchHint') }}</span>
      </button>
    </div>

    <div class="m-chat__composer">
      <ChatComposer
        v-model="query"
        :placeholder="t('mobile.chat.placeholder')"
        :streaming="chatLoading"
        :show-clear-button="false"
        size="default"
        @submit="send"
        @stop="stop"
      />
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端对话页：**打开即续上当前位置的最后一次会话**（由「对话」标签进入）。
 *
 * - 位置（云端/设备）由「我的 → 会话」切换；本页只读展示并透传
 *   `?device_id=`（云端传空串=解绑，设备传 id），与后端会话绑定语义一致；
 * - 流式处理复用共享的 `applyChatStreamEvent`（与桌面 HomeView 同源，
 *   非平行实现）；停止复用 `useStopAssistantAgentChat`；
 * - 历史消息复用 `useGetConversationMessagesWithPage`（最新在前，
 *   渲染时 reverse；与桌面一致的顺序约定）。
 */
import { computed, inject, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useAccountStore } from '@/stores/account'
import { QueueEvent } from '@/config'
import { ASSISTANT_APP } from '@/config/brand'
import AiMessage from '@/components/AiMessage.vue'
import HumanMessage from '@/components/HumanMessage.vue'
import ChatComposer from '@/components/ChatComposer.vue'
import { useAssistantAgentChat, useStopAssistantAgentChat } from '@/hooks/use-assistant-agent'
import { useGetConversationMessagesWithPage } from '@/hooks/use-conversation'
import { getRecentConversations, getConversationPlacements } from '@/services/conversation'
import {
  applyChatStreamEvent,
  createChatRenderId,
  type StreamState,
} from '@/views/shared/chat-stream'
import { MOBILE_SHELL_CONTEXT, useMobileShell } from './use-mobile-shell'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const accountStore = useAccountStore()
const context = inject(MOBILE_SHELL_CONTEXT, null)
const openDrawer = context?.openDrawer
const { nav, place } = useMobileShell()

const { loading: chatLoading, handleAssistantAgentChat } = useAssistantAgentChat()
const { handleStopAssistantAgentChat } = useStopAssistantAgentChat()
const { loading: historyLoading, messages, loadConversationMessagesWithPage } =
  useGetConversationMessagesWithPage()

const query = ref('')
const streamEl = ref<HTMLElement | null>(null)
const conversationId = ref('')
const taskId = ref('')
const chatTitle = ref('')
const placeLabel = ref('')

type DisplayMessage = {
  id: string
  query?: string
  image_urls?: string[]
  invoke_from?: string
  answer?: string
  answer_parts?: Record<string, unknown>[]
  artifacts?: Record<string, unknown>[]
  agent_thoughts?: Record<string, unknown>[]
  latency?: number
  total_token_count?: number
  credits?: number
  loading?: boolean
  render_id?: string
}

const displayMessages = computed(() =>
  (messages.value as unknown as DisplayMessage[]).slice().reverse(),
)

const scrollToBottom = async () => {
  await nextTick()
  const el = streamEl.value
  if (el) el.scrollTop = el.scrollHeight
}

watch(messages, scrollToBottom, { deep: true, flush: 'post' })

/** 位置展示名（云端固定；设备取注册名，缺失时兜底）。 */
const loadPlaceLabel = async () => {
  if (place.value === 'cloud') {
    placeLabel.value = t('mobile.place.cloud')
    return
  }
  try {
    const resp = await getConversationPlacements()
    const hit = (resp.data || []).find((p) => p.device_id === place.value)
    placeLabel.value = hit?.name || t('mobile.place.unknownDevice')
  } catch {
    placeLabel.value = t('mobile.place.unknownDevice')
  }
}

/** 打开会话：优先 query 指定；否则取当前位置的最近一条（「最后一次回复」）。 */
const openConversation = async () => {
  const fromQuery = String(route.query.conversation_id || '').trim()
  if (fromQuery) {
    conversationId.value = fromQuery
  } else {
    try {
      const resp = await getRecentConversations(1, place.value)
      const latest = (resp.data || [])[0] as { id?: string; name?: string } | undefined
      conversationId.value = latest?.id || ''
      chatTitle.value = latest?.name || ''
    } catch {
      conversationId.value = ''
    }
  }
  if (conversationId.value) {
    await loadConversationMessagesWithPage(conversationId.value, true)
    await scrollToBottom()
  }
}

/** 发送（流式处理与桌面同源：applyChatStreamEvent）。 */
const send = async () => {
  const text = query.value.trim()
  if (!text || chatLoading.value) return

  const streaming = {
    id: '',
    conversation_id: conversationId.value,
    query: text,
    image_urls: [] as string[],
    answer: '',
    answer_parts: [] as unknown[],
    artifacts: [] as unknown[],
    agent_thoughts: [],
    latency: 0,
    total_token_count: 0,
    loading: true,
    render_id: createChatRenderId('mobile-chat'),
  } as unknown as Record<string, unknown> & { answer: string; agent_thoughts: unknown[] }

  messages.value = [streaming as never, ...(messages.value as never[])]
  query.value = ''
  taskId.value = ''
  await scrollToBottom()

  let streamState: StreamState = {
    position: 0,
    message_id: '',
    task_id: '',
    conversation_id: conversationId.value,
    billingEvents: [],
  }
  const startedAt = Date.now()

  try {
    await handleAssistantAgentChat(text, [], conversationId.value, (eventResponse) => {
      const result = applyChatStreamEvent(
        streaming as never,
        eventResponse as never,
        streamState,
      )
      streamState = result.state

      if (streamState.task_id && !taskId.value) taskId.value = streamState.task_id

      // 首轮由服务端建会话：同步 URL 便于刷新/分享
      if (
        streamState.conversation_id &&
        streamState.conversation_id !== conversationId.value
      ) {
        conversationId.value = streamState.conversation_id
        void router.replace({
          path: '/m/chat',
          query: { ...route.query, conversation_id: conversationId.value },
        })
      }

      if (String(eventResponse?.event || '') === QueueEvent.agentEnd) {
        streaming.loading = false
        streaming.latency = Math.round((Date.now() - startedAt) / 100) / 10
      }
    })
  } catch {
    streaming.loading = false
  } finally {
    streaming.loading = false
  }
}

const stop = async () => {
  if (!taskId.value) return
  await handleStopAssistantAgentChat(taskId.value)
}

const goHistory = () => {
  void router.push({ path: '/m/sessions' })
}

const goMine = () => {
  void router.push({ path: '/m/mine' })
}

const startNew = () => {
  conversationId.value = ''
  chatTitle.value = ''
  messages.value = []
  void router.replace({ path: '/m/chat', query: { device_id: route.query.device_id } })
}

onMounted(async () => {
  await loadPlaceLabel()
  // 位置变化（从「我的」切换后返回）→ 重新打开该位置的最后会话
  await openConversation()
})

watch(place, async () => {
  await loadPlaceLabel()
  startNew()
  await openConversation()
})
</script>

<style scoped>
.m-chat {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}
.m-chat__head {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 10px 4px;
  flex: 0 0 auto;
}
.m-chat__title {
  appearance: none;
  border: 0;
  background: transparent;
  font: inherit;
  font-size: 15px;
  font-weight: 500;
  color: var(--aicss-text);
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-align: center;
  cursor: pointer;
  padding: 4px;
}
.m-iconbtn {
  appearance: none;
  border: 1px solid transparent;
  background: transparent;
  color: var(--aicss-text-2);
  width: 34px;
  height: 34px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex: 0 0 auto;
}
.m-iconbtn:hover { background: var(--aicss-surface-2); }

.m-chat__stream {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  padding: 6px 12px 4px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.m-chat__turn { display: flex; flex-direction: column; gap: 14px; }
.m-chat__state { color: var(--aicss-muted); text-align: center; padding: 12px 0; }

.m-chat__empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 48px 20px;
  text-align: center;
  color: var(--aicss-muted);
}
.m-chat__empty-icon { font-size: 30px; color: var(--aicss-subtle); }
.m-chat__empty-hint { font-size: 12px; margin: 0; }

.m-chat__chiprow { display: flex; padding: 2px 12px 6px; flex: 0 0 auto; }
.m-chip {
  appearance: none;
  font: inherit;
  font-size: 12px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--aicss-border-strong);
  background: var(--aicss-surface-2);
  color: var(--aicss-text-2);
  border-radius: 999px;
  padding: 4px 11px;
  cursor: pointer;
}
.m-chip__dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: var(--aicss-accent);
}
.m-chip__dot.is-off { background: var(--aicss-subtle); }
.m-chip__hint { color: var(--aicss-subtle); font-size: 11px; }

.m-chat__composer {
  flex: 0 0 auto;
  padding: 0 12px calc(10px + env(safe-area-inset-bottom, 0));
}
</style>
