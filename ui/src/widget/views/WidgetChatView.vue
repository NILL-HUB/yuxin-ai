<template>
  <div class="wc">
    <div ref="streamEl" class="wc-stream">
      <p v-if="historyLoading" class="wc-state">{{ t('mobile.common.loading') }}</p>

      <div
        v-for="item in displayMessages"
        :key="item.render_id || item.id || item.created_at"
        class="wc-turn"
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
          :show_feedback="false"
          agent_thought_variant="inline"
          :agent_thought_default_visible="false"
          message_class=""
        />
      </div>

      <div v-if="!displayMessages.length && !historyLoading" class="wc-empty">
        <p class="wc-empty-title">{{ t('widget.chat.emptyTitle') }}</p>
        <p class="wc-empty-hint">{{ t('widget.chat.emptyHint') }}</p>
      </div>
    </div>

    <div class="wc-composer">
      <ChatComposer
        v-model="query"
        :placeholder="t('widget.chat.placeholder')"
        :streaming="streaming || chatLoading"
        :show-clear-button="false"
        :image-urls="[]"
        :show-image-previews="false"
        :upload-loading="false"
        :upload-disabled="true"
        :upload-disabled-title="t('widget.chat.loginFirst')"
        :audio-to-text-loading="audioToTextLoading"
        :is-recording="isRecording"
        :allow-submit-while-streaming="false"
        size="default"
        @submit="submit"
        @stop="stop"
        @start-record="startRecord"
        @stop-record="stopRecord"
      />
      <div class="wc-meta">
        <span class="wc-chip brand">{{ t('widget.sessions.cloud') }}</span>
        <span class="wc-chip">小钰</span>
        <span class="wc-meta-hint">{{ chatHint }}</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 组件 · 对话视图：完整对话（流式/工具卡/停止）+ 语音输入。
 * 消息渲染复用 AiMessage / HumanMessage / ChatComposer（与移动端/桌面同源）。
 */
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import AudioRecorder from 'js-audio-recorder'

import AiMessage from '@/shared/components/AiMessage.vue'
import HumanMessage from '@/shared/components/HumanMessage.vue'
import ChatComposer from '@/shared/components/ChatComposer.vue'
import { ASSISTANT_APP } from '@/shared/config/brand'
import { useAccountStore } from '@/shared/stores/account'
import { useAudioToText } from '@/shared/hooks/use-audio'
import { useWidgetChat } from '../use-widget-chat'

type RecorderLike = {
  start: () => Promise<unknown> | unknown
  stop: () => Promise<unknown> | unknown
  getWAVBlob: () => Blob
}

const props = withDefaults(defineProps<{ initialConversationId?: string; deviceId?: string }>(), {
  initialConversationId: '',
  deviceId: '',
})
const emit = defineEmits<{ (event: 'sent', conversationId: string): void }>()

const { t } = useI18n()
const accountStore = useAccountStore()
const { text: audioText, handleAudioToText } = useAudioToText()

const {
  conversationId,
  chatLoading,
  historyLoading,
  displayMessages,
  streaming,
  loadHistory,
  reset,
  send,
  stop,
} = useWidgetChat()

const query = ref('')
const isRecording = ref(false)
const streamEl = ref<HTMLElement | null>(null)
let recorder: RecorderLike | null = null

const chatHint = computed(() =>
  streaming.value ? t('widget.chat.thinking') : t('widget.hint'),
)

const scrollToBottom = async () => {
  await nextTick()
  if (streamEl.value) streamEl.value.scrollTop = streamEl.value.scrollHeight
}

const submit = async () => {
  const text = query.value
  if (!text.trim() || streaming.value) return
  query.value = ''
  await scrollToBottom()
  try {
    await send(text, props.deviceId)
    emit('sent', conversationId.value)
  } catch {
    /* 错误已在 hook 内标记 */
  } finally {
    await scrollToBottom()
  }
}

const startRecord = async () => {
  if (isRecording.value) return
  recorder = new AudioRecorder() as unknown as RecorderLike
  try {
    isRecording.value = true
    await recorder.start()
  } catch {
    isRecording.value = false
    recorder = null
  }
}

const stopRecord = async () => {
  if (!recorder) return
  try {
    await recorder.stop()
    await handleAudioToText(recorder.getWAVBlob())
    if (audioText.value) query.value = audioText.value
  } catch {
    /* 转写失败保留手输 */
  } finally {
    isRecording.value = false
    recorder = null
  }
}

const openConversation = async (id: string) => {
  await loadHistory(id)
  await scrollToBottom()
}

const startNew = () => {
  reset()
  query.value = ''
}

defineExpose({ openConversation, startNew, conversationId })

onMounted(async () => {
  if (props.initialConversationId) {
    await openConversation(props.initialConversationId)
  }
})

onUnmounted(() => {
  if (recorder) {
    try {
      void recorder.stop()
    } catch {
      /* 忽略 */
    }
    recorder = null
  }
})
</script>

<style scoped>
.wc {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.wc-stream {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 14px 8px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.wc-turn {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.wc-state {
  margin: 8px 0;
  text-align: center;
  font-size: 11.5px;
  color: var(--aicss-muted);
}
.wc-empty {
  margin: auto;
  text-align: center;
  padding: 24px 12px;
}
.wc-empty-title {
  margin: 0;
  font-size: 16px;
  font-weight: 800;
  color: var(--aicss-text);
}
.wc-empty-hint {
  margin: 8px 0 0;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--aicss-muted);
}
.wc-composer {
  flex: 0 0 auto;
  padding: 6px 12px 12px;
  border-top: 1px solid var(--aicss-border);
}
.wc-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
}
.wc-chip {
  font-size: 10px;
  padding: 3px 9px;
  border-radius: 999px;
  color: var(--aicss-text-2);
  background: var(--aicss-surface-2);
  border: 1px solid var(--aicss-border);
}
.wc-chip.brand {
  color: var(--aicss-accent-text);
  background: var(--aicss-accent-soft);
  border-color: transparent;
}
.wc-meta-hint {
  margin-left: auto;
  font-size: 10px;
  color: var(--aicss-subtle);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>
