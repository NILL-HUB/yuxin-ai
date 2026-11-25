<script setup lang="ts">
import AiMessage from '@/shared/components/AiMessage.vue'
import HumanMessage from '@/shared/components/HumanMessage.vue'
import { nextTick, ref, watch, type PropType } from 'vue'
import { DynamicScroller, DynamicScrollerItem } from 'vue-virtual-scroller'
import 'vue-virtual-scroller/dist/vue-virtual-scroller.css'
import {
  CHAT_MESSAGE_MIN_ITEM_SIZE,
  buildChatMessageSizeDependencies,
} from '@/shared/views/chat-message-size'
import type { RenderableStreamMessage } from '@/shared/views/chat-stream'

type TimelineMessage = RenderableStreamMessage & {
  query: string
  image_urls: string[]
  suggested_questions?: string[]
}

const props = defineProps({
  messages: {
    type: Array as PropType<TimelineMessage[]>,
    default: () => [],
    required: true,
  },
  account: {
    type: Object as PropType<{ name: string; avatar: string }>,
    default: () => ({ name: '', avatar: '' }),
    required: true,
  },
  app: {
    type: Object,
    default: () => ({}),
    required: true,
  },
  loading: { type: Boolean, default: false },
  textToSpeechEnable: { type: Boolean, default: true },
  // 反馈入口需要会话归属；调用方无会话上下文时留空，AiMessage 自动隐藏赞/踩
  conversation_id: { type: String, default: '' },
})

// 建议问题点击需向上转发：此前 AiMessage 的 selectSuggestedQuestion 事件在本层被丢弃，
// 调用方（我的应用面板等）拿不到点击（历史缺陷：中间层丢事件）。
const emit = defineEmits<{ (e: 'selectSuggestedQuestion', question: string): void }>()

const scroller = ref<{ $el?: HTMLElement; scrollToBottom?: () => void } | null>(null)
let scrollToBottomScheduled = false

const scheduleScrollToBottom = () => {
  if (scrollToBottomScheduled) return
  scrollToBottomScheduled = true

  const flushScrollToBottom = () => {
    scrollToBottomScheduled = false
    void nextTick(() => {
      void scrollToBottom()
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => {
          void scrollToBottom()
        })
      }
    })
  }

  if (typeof requestAnimationFrame === 'function') {
    requestAnimationFrame(flushScrollToBottom)
    return
  }
  setTimeout(flushScrollToBottom, 16)
}

const scrollToBottom = async () => {
  await nextTick()
  scroller.value?.scrollToBottom?.()
  const element = scroller.value?.$el as HTMLElement | undefined
  if (element) element.scrollTop = element.scrollHeight
}

watch(
  () => props.messages.length,
  () => {
    scheduleScrollToBottom()
  },
)

defineExpose({ scrollToBottom })
</script>

<template>
  <dynamic-scroller
    ref="scroller"
    :items="props.messages.slice().reverse()"
    :min-item-size="CHAT_MESSAGE_MIN_ITEM_SIZE"
    key-field="render_id"
    class="h-full min-h-0 overflow-y-auto scrollbar-w-none"
  >
    <template #default="{ item, active }">
      <dynamic-scroller-item
        :key="item.render_id"
        :item="item"
        :active="active"
        :data-index="item.id"
        :size-dependencies="
          buildChatMessageSizeDependencies(item, props.loading && item.id === props.messages[0]?.id)
        "
      >
        <div class="flex flex-col gap-6 py-6">
          <human-message :account="props.account" :query="item.query || ''" :image_urls="item.image_urls || []" />
          <ai-message
            :message_id="item.id"
            :conversation_id="props.conversation_id"
            :show_feedback="item.id === props.messages[0]?.id"
            :feedback="item.feedback || null"
            :enable_text_to_speech="props.textToSpeechEnable"
            :agent_thoughts="item.agent_thoughts || []"
            :answer="item.answer"
            :answer_parts="item.answer_parts || []"
            :artifacts="item.artifacts || []"
            :app="props.app"
            :suggested_questions="item.suggested_questions || []"
            :loading="props.loading && item.id === props.messages[0]?.id"
            :stopped="String(item.status || '') === 'stop' || Boolean(item.stopped)"
            :latency="item.latency || 0"
            :total_token_count="item.total_token_count || 0"
            @select-suggested-question="(question: string) => emit('selectSuggestedQuestion', question)"
          />
        </div>
      </dynamic-scroller-item>
    </template>
  </dynamic-scroller>
</template>
