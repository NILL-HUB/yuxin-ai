<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import { chatAgent, listAgents, type AdminAgent, type ChatFrame } from '@/shared/services/admin-agents'
import { getErrorMessage } from '@/shared/utils/error'
import { getAgentAvatarStyle, getAgentAvatarText } from '@/admin/utils/admin-agent-display'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()

const agentId = computed(() => String(route.params.agentId || ''))
const agents = ref<AdminAgent[]>([])
const agent = computed(() => agents.value.find((item) => item.id === agentId.value) || null)
const loading = ref(false)
const streaming = ref(false)
const error = ref('')
const input = ref('')
const conversationId = ref<string | null>(null)
const messages = ref<{ role: 'user' | 'assistant'; content: string }[]>([])
const listRef = ref<HTMLElement | null>(null)

const loadAgents = async () => {
  loading.value = true
  error.value = ''
  try {
    agents.value = await listAgents()
  } catch (err) {
    error.value = getErrorMessage(err, t('admin.workspace.common.retry'))
  } finally {
    loading.value = false
  }
}

const scrollToBottom = async () => {
  await nextTick()
  if (listRef.value) listRef.value.scrollTop = listRef.value.scrollHeight
}

const handleFrame = (frame: ChatFrame) => {
  const data = frame.data || {}
  if (frame.event === 'message' && data.conversation_id) {
    conversationId.value = String(data.conversation_id)
  } else if (frame.event === 'answer') {
    messages.value.push({ role: 'assistant', content: String(data.answer || '') })
    void scrollToBottom()
  } else if (frame.event === 'error') {
    error.value = String(data.error || t('admin.workspace.common.retry'))
  }
}

const send = async () => {
  const text = input.value.trim()
  if (!text || !agentId.value || streaming.value) return
  input.value = ''
  error.value = ''
  messages.value.push({ role: 'user', content: text })
  streaming.value = true
  void scrollToBottom()
  try {
    await chatAgent(
      agentId.value,
      { query: text, conversation_id: conversationId.value },
      handleFrame,
    )
  } catch (err) {
    error.value = getErrorMessage(err, t('admin.workspace.common.retry'))
    Message.error(error.value)
  } finally {
    streaming.value = false
    void scrollToBottom()
  }
}

const openAgent = (id: string) => {
  conversationId.value = null
  messages.value = []
  void router.push(`/admin/m/chat/${id}`)
}

watch(agentId, () => {
  conversationId.value = null
  messages.value = []
  error.value = ''
})

onMounted(loadAgents)
</script>

<template>
  <div class="mc-page">
    <template v-if="!agentId">
      <header class="mc-head mc-head--picker">
        <div>
          <h1>{{ t('admin.workspace.chat.selectTitle') }}</h1>
          <p>{{ t('admin.workspace.chat.selectHint') }}</p>
        </div>
        <button class="mc-manage" @click="router.push('/admin/m/agents')">
          {{ t('admin.workspace.mobile.agents.manage') }}
        </button>
      </header>
      <p v-if="error" class="mc-error">{{ error }}</p>
      <p v-if="!loading && !agents.length" class="mc-empty">{{ t('admin.workspace.chat.empty') }}</p>
      <button v-for="item in agents" :key="item.id" class="mc-agent" @click="openAgent(item.id)">
        <span class="mc-avatar" :style="getAgentAvatarStyle(item.id)">{{ getAgentAvatarText(item.name) }}</span>
        <span class="mc-agent-main">
          <strong>{{ item.name }}</strong>
          <small>{{ item.description || '—' }}</small>
        </span>
        <span class="mc-arrow">›</span>
      </button>
    </template>

    <template v-else>
      <header class="mc-head mc-head--chat">
        <button class="mc-back" @click="router.push('/admin/m/chat')">‹</button>
        <div>
          <h1>{{ agent?.name || agentId.slice(0, 8) }}</h1>
          <p>{{ agent?.description || '' }}</p>
        </div>
      </header>

      <div ref="listRef" class="mc-messages">
        <p v-if="!messages.length && !streaming" class="mc-empty">{{ t('admin.workspace.mobile.emptyMessages') }}</p>
        <div v-for="(item, index) in messages" :key="index" class="mc-msg" :class="`mc-msg--${item.role}`">
          <p>{{ item.content }}</p>
        </div>
        <p v-if="streaming" class="mc-thinking">{{ t('admin.workspace.mobile.thinking') }}</p>
        <p v-if="error" class="mc-error">{{ error }}</p>
      </div>

      <div class="mc-composer">
        <input
          v-model="input"
          :placeholder="t('admin.workspace.mobile.inputPlaceholder')"
          :disabled="streaming"
          @keyup.enter="send"
        />
        <button :disabled="streaming || !input.trim()" @click="send">
          {{ t('admin.workspace.mobile.send') }}
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.mc-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 14px 18px;
  min-height: 100%;
}

.mc-head h1 {
  margin: 0;
  font-size: 20px;
  color: var(--color-text-1);
}

.mc-head p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--color-text-3);
}

.mc-head--picker {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.mc-manage {
  flex: 0 0 auto;
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 6px 10px;
  font-size: 11px;
}

.mc-head--chat {
  display: flex;
  align-items: center;
  gap: 10px;
}

.mc-back {
  width: 30px;
  height: 30px;
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  font-size: 20px;
  line-height: 1;
}

.mc-agent {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px;
  border: 1px solid var(--color-border-2);
  border-radius: 12px;
  background: var(--color-bg-2);
  text-align: left;
  color: inherit;
}

.mc-avatar {
  width: 38px;
  height: 38px;
  flex: 0 0 38px;
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  font-size: 13px;
  font-weight: 700;
}

.mc-agent-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  flex: 1;
}

.mc-agent-main strong {
  font-size: 14px;
  color: var(--color-text-1);
}

.mc-agent-main small {
  font-size: 11px;
  color: var(--color-text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mc-arrow {
  color: var(--color-text-3);
  font-size: 18px;
}

.mc-messages {
  flex: 1;
  min-height: 40vh;
  display: flex;
  flex-direction: column;
  gap: 10px;
  overflow-y: auto;
}

.mc-msg {
  max-width: 88%;
  padding: 9px 11px;
  border-radius: 12px;
  font-size: 13px;
  line-height: 1.55;
}

.mc-msg p {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}

.mc-msg--user {
  align-self: flex-end;
  background: var(--aicss-accent);
  color: #fff;
}

.mc-msg--assistant {
  align-self: flex-start;
  background: var(--color-fill-2);
  color: var(--color-text-1);
}

.mc-thinking,
.mc-empty {
  margin: 12px 0;
  text-align: center;
  font-size: 12px;
  color: var(--color-text-3);
}

.mc-error {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--aicss-danger-soft);
  color: var(--aicss-danger);
  font-size: 12px;
}

.mc-composer {
  display: flex;
  gap: 8px;
  padding-top: 6px;
}

.mc-composer input {
  flex: 1;
  min-width: 0;
  height: 38px;
  padding: 0 12px;
  border: 1px solid var(--color-border-2);
  border-radius: 10px;
  background: var(--color-bg-2);
  color: var(--color-text-1);
  font-size: 13px;
}

.mc-composer button {
  height: 38px;
  padding: 0 14px;
  border: none;
  border-radius: 10px;
  background: var(--aicss-accent);
  color: #fff;
  font-size: 13px;
}

.mc-composer button:disabled {
  opacity: 0.5;
}
</style>
