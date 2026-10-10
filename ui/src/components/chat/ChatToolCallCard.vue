<script setup lang="ts">
/**
 * 工具调用卡（对话 UI 组件层）。
 *
 * 用户面只显示「中文工具名 + 口语化状态」（工具中文名由后端 `resolve_tool_label`
 * 解析，绝不回退英文原名）；管理端调试面传 `technical` 时展开区额外显示参数与原始结果。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import ChatCollapsibleCard from './ChatCollapsibleCard.vue'
import type { TaskProgressPayload } from '@/views/shared/chat-stream'

const props = withDefaults(
  defineProps<{
    payload: TaskProgressPayload
    /** 管理端调试面：展开区显示参数/原始结果（用户面不传） */
    technical?: boolean
    /** 工具调用参数（technical 时显示） */
    toolInput?: Record<string, unknown>
    /** 工具原始结果（technical 时显示） */
    toolResult?: string
  }>(),
  {
    technical: false,
    toolInput: () => ({}),
    toolResult: '',
  },
)

const { t } = useI18n()

const REASON_KEYS: Record<string, string> = {
  blocked: 'chat.progress.reason.blocked',
  cancelled: 'chat.progress.reason.cancelled',
  timeout: 'chat.progress.reason.timeout',
  redirected: 'chat.progress.reason.redirected',
  interrupted: 'chat.progress.reason.interrupted',
  replayed: 'chat.progress.reason.replayed',
  suspended: 'chat.progress.reason.suspended',
  error: 'chat.progress.reason.error',
}

/** 工具类别 → 图标（按名字关键字粗分，避免为每个工具建表） */
const iconComponent = computed(() => {
  const name = String(props.payload.tool_label || '')
  const rawTool = String((props.toolInput || {})['name'] || '')
  const haystack = `${name}${rawTool}`
  if (/搜索|检索|知识库|网页/.test(haystack)) return 'icon-search'
  if (/代码|执行|终端|命令/.test(haystack)) return 'icon-code'
  if (/文件|目录|保存|写入/.test(haystack)) return 'icon-file'
  if (/电脑|浏览器|设备|快照/.test(haystack)) return 'icon-computer'
  return 'icon-tool'
})

const status = computed(() => {
  const raw = String(props.payload.status || '')
  if (raw === 'running' || raw === 'success' || raw === 'error' || raw === 'pending') {
    return raw as 'pending' | 'running' | 'success' | 'error'
  }
  return 'pending' as const
})

const title = computed(() => {
  const label = String(props.payload.tool_label || t('chat.progress.fallbackTool'))
  if (status.value === 'success') return t('chat.progress.toolSuccess', { tool: label })
  if (status.value === 'error') {
    const reasonKey = REASON_KEYS[String(props.payload.reason || '')]
    return reasonKey
      ? t('chat.progress.toolFailedWithReason', { tool: label, reason: t(reasonKey) })
      : t('chat.progress.toolFailed', { tool: label })
  }
  return t('chat.progress.toolRunning', { tool: label })
})

const hasTechnicalBody = computed(
  () => props.technical && (Object.keys(props.toolInput || {}).length > 0 || !!props.toolResult),
)

const technicalInput = computed(() => JSON.stringify(props.toolInput || {}, null, 2))
</script>

<template>
  <ChatCollapsibleCard
    :title="title"
    :status="status"
    :duration-ms="Number(payload.duration_ms || 0)"
    :collapsible="hasTechnicalBody"
    :default-open="false"
    data-test="chat-tool-call-card"
  >
    <template #icon>
      <component :is="iconComponent" />
    </template>
    <pre v-if="technical" class="chat-tool-call__code">{{ technicalInput }}</pre>
    <pre v-if="technical && toolResult" class="chat-tool-call__code">{{ toolResult }}</pre>
  </ChatCollapsibleCard>
</template>

<style scoped>
.chat-tool-call__code {
  margin: 0 0 6px;
  padding: 8px;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
  color: var(--aicss-text);
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.chat-tool-call__code:last-child {
  margin-bottom: 0;
}
</style>
