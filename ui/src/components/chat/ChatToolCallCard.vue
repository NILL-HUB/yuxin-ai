<script setup lang="ts">
/**
 * 工具调用卡（对话 UI 组件层）。
 *
 * 用户面只显示「中文工具名 + 口语化状态」（工具中文名由后端 `resolve_tool_label`
 * 解析，绝不回退英文原名）；管理端调试面传 `technical` 时展开区额外显示参数与原始结果。
 */
import { computed, ref } from 'vue'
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

// ── 工具声明「需要用户做个动作」时的对话内入口 ────────────────────────────────
//
// 设计取向（2026-10-14 与用户确认）：**瞬时动作放对话内**（登录扫码/授权/确认），
// 用户注意力就在这条消息上，不必去别处找入口；长时/大面积作业（实时浏览器画面、
// 成片时间轴预览）留给右侧「工作台」面板（随发布链路一起上）。
//
// 平台登录由**桌面端**打开真实浏览器窗口完成（登录态留在用户电脑上），前端只负责触发与展示。
type PlatformDesktopBridge = {
  platformLogin?: (platform: string) => Promise<{ ok: boolean; reason?: string }>
  platformSessions?: () => Promise<{
    sessions?: Array<{ platform: string; logged_in: boolean }>
  }>
}
const desktopBridge = (window as unknown as { yujianwoDesktop?: PlatformDesktopBridge })
  .yujianwoDesktop

const actionType = computed(() => String(props.payload.user_action?.type || ''))
const actionPlatform = computed(() => String(props.payload.user_action?.platform || ''))
const actionPlatformName = computed(
  () => String(props.payload.user_action?.platform_name || actionPlatform.value),
)
const actionBusy = ref(false)
const actionNote = ref('')
const actionDone = ref(false)

const canRunAction = computed(
  () => actionType.value === 'platform_login' && Boolean(desktopBridge?.platformLogin),
)

const runUserAction = async () => {
  if (!canRunAction.value || actionBusy.value) return
  actionBusy.value = true
  actionNote.value = t('chat.progress.actionLoginOpening')
  try {
    const result = await desktopBridge!.platformLogin!(actionPlatform.value)
    if (result?.ok) {
      actionDone.value = true
      actionNote.value = t('chat.progress.actionLoginSuccess', { platform: actionPlatformName.value })
    } else if (result?.reason === 'window_closed') {
      actionNote.value = t('chat.progress.actionLoginClosed')
    } else {
      actionNote.value = t('chat.progress.actionLoginFailed', {
        reason: result?.reason || 'unknown',
      })
    }
  } catch {
    actionNote.value = t('chat.progress.actionLoginFailed', { reason: 'unknown' })
  } finally {
    actionBusy.value = false
  }
}
</script>

<template>
  <ChatCollapsibleCard
    :title="title"
    :status="status"
    :duration-ms="Number(payload.duration_ms || 0)"
    :collapsible="hasTechnicalBody || actionType !== ''"
    :default-open="actionType !== ''"
    data-test="chat-tool-call-card"
  >
    <template #icon>
      <component :is="iconComponent" />
    </template>
    <div
      v-if="actionType === 'platform_login'"
      class="chat-tool-call__action"
      data-test="chat-tool-call-action"
    >
      <span class="chat-tool-call__action-text">
        {{
          actionDone
            ? t('chat.progress.actionLoggedIn', { platform: actionPlatformName })
            : t('chat.progress.actionLoginHint', { platform: actionPlatformName })
        }}
      </span>
      <a-button
        v-if="!actionDone"
        size="mini"
        type="primary"
        :loading="actionBusy"
        :disabled="!canRunAction"
        @click="runUserAction"
      >
        {{ t('chat.progress.actionLoginButton') }}
      </a-button>
      <span v-if="actionNote" class="chat-tool-call__action-note">{{ actionNote }}</span>
      <span v-if="!canRunAction" class="chat-tool-call__action-note">
        {{ t('chat.progress.actionLoginDesktopOnly') }}
      </span>
    </div>
    <pre v-if="technical" class="chat-tool-call__code">{{ technicalInput }}</pre>
    <pre v-if="technical && toolResult" class="chat-tool-call__code">{{ toolResult }}</pre>
  </ChatCollapsibleCard>
</template>

<style scoped>
.chat-tool-call__action {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  padding: 8px;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
  font-size: 12px;
  color: var(--aicss-text);
}

.chat-tool-call__action-text {
  flex: 1 1 auto;
  min-width: 160px;
}

.chat-tool-call__action-note {
  flex: 1 1 100%;
  color: var(--aicss-text-secondary, var(--aicss-text));
  opacity: 0.75;
}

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
