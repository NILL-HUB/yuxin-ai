<script setup lang="ts">
/**
 * 子代理卡（对话 UI 组件层）。
 *
 * 对齐 ZCode 的子智能体卡片：一张卡对应一个被派发的智能体，标题行显示任务名与状态，
 * 卡内是该智能体**正在干活的实时明细**（工具步骤逐行追加），完成后显示结果摘要。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import ChatCollapsibleCard from './ChatCollapsibleCard.vue'
import ChatStepCard from './ChatStepCard.vue'
import XiaoyuMark from './XiaoyuMark.vue'
import AppButton from '@/shared/components/AppButton.vue'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'
import type { TaskProgressPayload } from '@/shared/views/chat-stream'

export type ChatAgentCardData = {
  id: string
  name: string
  status: string
  text: string
  details: Array<{ key: string, payload: TaskProgressPayload }>
}

const props = withDefaults(
  defineProps<{
    card: ChatAgentCardData
    /** 管理端调试面：明细卡展开参数/原始结果 */
    technical?: boolean
  }>(),
  { technical: false },
)

const emit = defineEmits<{ (e: 'open', taskId: string): void }>()

const { t } = useI18n()

const status = computed(() => {
  const raw = String(props.card.status || '')
  if (raw === 'running' || raw === 'success' || raw === 'error' || raw === 'pending' || raw === 'cancelled') {
    return raw as 'pending' | 'running' | 'success' | 'error' | 'cancelled'
  }
  return 'pending' as const
})

const STATUS_KEYS: Record<string, string> = {
  pending: 'chat.progress.agentSummary.pending',
  running: 'chat.progress.agentSummary.running',
  success: 'chat.progress.agentSummary.success',
  error: 'chat.progress.agentSummary.error',
  cancelled: 'chat.progress.agentSummary.cancelled',
}

/** 折叠摘要：状态 + 已完成/进行中的步骤数，让用户一眼看出子代理干到哪了。 */
const summary = computed(() =>
  t(STATUS_KEYS[status.value] || STATUS_KEYS.pending, { count: props.card.details.length }),
)

/** 运行中的卡片默认展开（实时明细可见），结束后收起 */
const defaultOpen = computed(() => status.value === 'running')
</script>

<template>
  <ChatCollapsibleCard
    :title="card.name || t('chat.cards.agentFallback')"
    :summary="summary"
    :status="status"
    :default-open="defaultOpen"
    :collapsible="card.details.length > 0 || !!card.text"
    tone="brand"
    data-test="chat-agent-card"
  >
    <template #icon>
      <!-- 小钰符号（玉环）：完整/运转/等人/断裂/收束五态，替代通用机器人图标 -->
      <XiaoyuMark :status="card.status" :size="15" />
    </template>
    <div v-if="card.details.length > 0" class="chat-agent-card__details">
      <ChatStepCard
        v-for="detail in card.details"
        :key="detail.key"
        :payload="detail.payload"
        :technical="props.technical"
      />
    </div>
    <!-- 子代理结果是模型生成文本：按 Markdown 渲染（多行/列表/代码不塌陷）；
         标题与折叠摘要仍是单行纯文本。 -->
    <MarkdownContent
      v-if="card.text"
      :content="card.text"
      variant="compact"
      class="chat-agent-card__text"
      data-test="chat-agent-card-text"
    />
    <div v-if="card.details.length > 0" class="chat-agent-card__actions">
      <AppButton variant="text" size="mini" @click="emit('open', card.id)">
        {{ t('chat.progress.tasks.open') }}
      </AppButton>
    </div>
  </ChatCollapsibleCard>
</template>

<style scoped>
.chat-agent-card__details {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.chat-agent-card__text {
  margin: 6px 0 0;
  color: var(--aicss-muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.chat-agent-card__actions {
  display: flex;
  justify-content: flex-end;
  margin-top: 6px;
}

.chat-agent-card__text :deep(.markdown-body) {
  color: inherit;
  font-size: 12.5px !important;
  line-height: 1.6;
}

.chat-agent-card__text :deep(.markdown-body > :first-child) {
  margin-top: 0;
}

.chat-agent-card__text :deep(.markdown-body > :last-child) {
  margin-bottom: 0;
}
</style>
