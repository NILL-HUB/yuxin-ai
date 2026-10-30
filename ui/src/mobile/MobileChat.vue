<template>
  <div class="m-chat">
    <header class="m-chat__head">
      <button
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.chat.back')"
        @click="goBack"
      >
        <icon-left />
      </button>
      <span class="m-chat__title">{{ chatTitle || t('mobile.chat.untitled') }}</span>
      <button
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.chat.newChat')"
        @click="pickerVisible = true"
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
          :conversation_id="item.conversation_id || conversationId || ''"
          :invoke_from="item.invoke_from"
          :agent_thoughts="item.agent_thoughts || []"
          :answer="item.answer || ''"
          :answer_parts="item.answer_parts || []"
          :credits="typeof item.credits === 'number' ? item.credits : -1"
          :artifacts="item.artifacts || []"
          :latency="item.latency || 0"
          :total_token_count="item.total_token_count || 0"
          :loading="Boolean(item.loading)"
          :show_feedback="feedbackKeyOf(item) === latestFeedbackKey"
          :feedback="item.feedback || null"
          agent_thought_variant="inline"
          :agent_thought_default_visible="false"
          message_class=""
        />
      </div>

      <div v-if="!displayMessages.length && !historyLoading" class="m-chat__empty">
        <icon-message class="m-chat__empty-icon" />
        <p>{{ t('mobile.chat.empty') }}</p>
        <p class="m-chat__empty-hint">{{ t('mobile.chat.emptyHintSimple') }}</p>
      </div>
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

    <MobilePlacePicker v-model:visible="pickerVisible" @select="onPickPlace" />
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端消息流页（`/m/session/:id`；`new` = 空白新会话）。
 *
 * 列表页（对话标签）负责选择会话与展示位置标识；本页只负责该会话的消息流：
 * 历史加载与流式处理全部复用共享实现（useGetConversationMessagesWithPage /
 * applyChatStreamEvent / useStopAssistantAgentChat），与桌面 HomeView 同源。
 *
 * `?device_id=` 仅用于**新建会话**（从「我的 → 会话」的设备板块进入时绑定位置，
 * 云端传空串=解绑）；已存在的会话不改动其绑定（后端缺省语义）。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useAccountStore } from '@/shared/stores/account'
import { QueueEvent } from '@/shared/config'
import { ASSISTANT_APP } from '@/shared/config/brand'
import AiMessage from '@/shared/components/AiMessage.vue'
import HumanMessage from '@/shared/components/HumanMessage.vue'
import ChatComposer from '@/shared/components/ChatComposer.vue'
import { useAssistantAgentChat, useStopAssistantAgentChat } from '@/shared/hooks/use-assistant-agent'
import { useGetConversationMessagesWithPage } from '@/shared/hooks/use-conversation'
import { getConversationName } from '@/shared/services/conversation'
import MobilePlacePicker from './MobilePlacePicker.vue'
import {
  applyChatStreamEvent,
  createChatRenderId,
  type StreamState,
} from '@/shared/views/chat-stream'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const accountStore = useAccountStore()

const { loading: chatLoading, handleAssistantAgentChat } = useAssistantAgentChat()
const { handleStopAssistantAgentChat } = useStopAssistantAgentChat()
const { loading: historyLoading, messages, loadConversationMessagesWithPage } =
  useGetConversationMessagesWithPage()

const query = ref('')
const streamEl = ref<HTMLElement | null>(null)
const conversationId = ref('')
const taskId = ref('')
const chatTitle = ref('')
// 当前轮次的 SSE 中止器：用户点停止时同时中止请求（后端随即取消本轮令牌）
let activeStreamAbortController: AbortController | null = null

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
  conversation_id?: string
  feedback?: { score?: number | null; comment?: string; reason?: string } | null
  created_at?: number | string
}

const displayMessages = computed(() =>
  (messages.value as unknown as DisplayMessage[]).slice().reverse(),
)

// 评价卡片只保留最新一条（与首页同口径：消息可能没有 id，用 render_id/created_at 兜底）
const feedbackKeyOf = (item: DisplayMessage) =>
  String(item?.render_id || item?.id || item?.created_at || '')
const latestFeedbackKey = computed(() => {
  const first = messages.value[0] as unknown as DisplayMessage | undefined
  if (!first || !first.answer) return ''
  return feedbackKeyOf(first)
})

const scrollToBottom = async () => {
  await nextTick()
  const el = streamEl.value
  if (el) el.scrollTop = el.scrollHeight
}

watch(messages, scrollToBottom, { deep: true, flush: 'post' })

const loadConversationName = async (id: string) => {
  try {
    const resp = (await getConversationName(id)) as unknown as { data?: { name?: string } }
    chatTitle.value = resp?.data?.name || ''
  } catch {
    chatTitle.value = ''
  }
}

/** 按路由参数打开会话：`new` = 空白流；其余 = 加载该会话历史。 */
const openSession = async () => {
  const param = String(route.params.id || '').trim()
  messages.value = []
  taskId.value = ''
  if (!param || param === 'new') {
    conversationId.value = ''
    chatTitle.value = ''
    return
  }
  conversationId.value = param
  await loadConversationName(param)
  await loadConversationMessagesWithPage(param, true)
  await scrollToBottom()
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
  const controller = new AbortController()
  activeStreamAbortController = controller

  try {
    await handleAssistantAgentChat(
      text,
      [],
      conversationId.value,
      (eventResponse) => {
        const result = applyChatStreamEvent(
          streaming as never,
          eventResponse as never,
          streamState,
        )
        streamState = result.state

        if (streamState.task_id && !taskId.value) taskId.value = streamState.task_id

        // 首轮由服务端建会话：同步路由与标题，便于刷新/分享
        if (
          streamState.conversation_id &&
          streamState.conversation_id !== conversationId.value
        ) {
          conversationId.value = streamState.conversation_id
          void router.replace({
            path: `/m/session/${conversationId.value}`,
            query: route.query,
          })
          void loadConversationName(conversationId.value)
        }

        if (String(eventResponse?.event || '') === QueueEvent.agentEnd) {
          streaming.loading = false
          streaming.latency = Math.round((Date.now() - startedAt) / 100) / 10
        }
      },
      controller.signal,
    )
  } catch {
    streaming.loading = false
  } finally {
    if (activeStreamAbortController === controller) {
      activeStreamAbortController = null
    }
    streaming.loading = false
  }
}

const stop = async () => {
  // 与桌面端一致：先中止 SSE 触发后端取消令牌，再调 stop 落库 STOP 状态。
  // 只调 stop 会让已进入浏览器等阻塞工具的调用继续跑。
  activeStreamAbortController?.abort()
  activeStreamAbortController = null
  if (!taskId.value) return
  try {
    await handleStopAssistantAgentChat(taskId.value)
  } catch {
    // 任务可能已经自然结束（404），中止 SSE 已达成停止展示的目的
  }
}

const goBack = () => {
  void router.push({ path: '/m/chat' })
}

const pickerVisible = ref(false)

/** 会话内「新建会话」：与列表页一致，先选执行环境再进入。 */
const onPickPlace = (payload: { type: 'cloud' | 'device'; deviceId: string }) => {
  void router.push({
    path: '/m/session/new',
    query: payload.type === 'cloud' ? {} : { device_id: payload.deviceId },
  })
}

onMounted(openSession)
watch(() => route.params.id, openSession)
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
  flex: 1;
  min-width: 0;
  font-size: 15px;
  font-weight: 500;
  color: var(--aicss-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-align: center;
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

.m-chat__composer {
  flex: 0 0 auto;
  padding: 6px 12px calc(10px + env(safe-area-inset-bottom, 0));
}
</style>
