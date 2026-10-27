<script setup lang="ts">
/**
 * 工具调用卡（对话 UI 组件层）。
 *
 * 用户面只显示「中文工具名 + 口语化状态」（工具中文名由后端 `resolve_tool_label`
 * 解析，绝不回退英文原名）；管理端调试面传 `technical` 时展开区额外显示参数与原始结果。
 */
import { computed, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import ChatCollapsibleCard from './ChatCollapsibleCard.vue'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'
import type { TaskProgressPayload } from '@/shared/views/chat-stream'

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

const emit = defineEmits<{ (e: 'send', text: string): void }>()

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

/** 同一批工具（同一个 AI 消息里的多个 tool_calls）：显示「同批 i/N」，让用户知道后面还有几步。 */
const batchLabel = computed(() => {
  const total = Number(props.payload.parallel_total || 0)
  if (total <= 1) return ''
  return t('chat.progress.batchIndex', {
    index: Number(props.payload.parallel_index || 1),
    total,
  })
})

const technicalInput = computed(() => JSON.stringify(props.toolInput || {}, null, 2))

// ── 工具声明「需要用户做个动作」时的对话内入口 ────────────────────────────────
//
// 设计取向（2026-10-14 与用户确认）：**瞬时动作放对话内**（登录扫码/授权/确认），
// 用户注意力就在这条消息上，不必去别处找入口；长时/大面积作业（实时浏览器画面、
// 成片时间轴预览）留给右侧「工作台」面板（随发布链路一起上）。
//
// 平台登录由**桌面端**打开真实浏览器窗口完成（登录态留在用户电脑上），前端只负责触发与展示。
type PlatformDesktopBridge = {
  platformLogin?: (
    platform: string,
    options?: { wait?: boolean },
  ) => Promise<{ ok: boolean; reason?: string; opened?: boolean }>
  platformSessions?: () => Promise<{
    sessions?: Array<{ platform: string; logged_in: boolean; qr_image?: string }>
  }>
  /** 登录终态推送（登录成功 / 用户关窗）——轮询看不到「窗口已关闭」 */
  onPlatformLoginResult?: (
    callback: (payload: { platform?: string; logged_in?: boolean; reason?: string }) => void,
  ) => () => void
}
const desktopBridge = (window as unknown as { yujianwoDesktop?: PlatformDesktopBridge })
  .yujianwoDesktop

const actionType = computed(() => String(props.payload.user_action?.type || ''))
const clarifyQuestion = computed(() => String(props.payload.user_action?.question || '').trim())
const clarifyOptions = computed(() =>
  (props.payload.user_action?.options || [])
    .map((item) => String(item || '').trim())
    .filter(Boolean)
    .slice(0, 4),
)
const actionPlatform = computed(() => String(props.payload.user_action?.platform || ''))
const actionPlatformName = computed(
  () => String(props.payload.user_action?.platform_name || actionPlatform.value),
)
const actionBusy = ref(false)
const actionNote = ref('')
const actionDone = ref(false)
// 二维码镜像：桌面端把登录窗口里的二维码上报到服务端，这里轮询取回并展示，
// 用户直接在对话里扫；登录成功（或二维码消失）后收起。
const actionQr = ref('')
let actionPollTimer: ReturnType<typeof setInterval> | null = null

const stopActionPoll = () => {
  if (actionPollTimer) clearInterval(actionPollTimer)
  actionPollTimer = null
}

const refreshActionState = async () => {
  if (!desktopBridge?.platformSessions) return
  try {
    const data = await desktopBridge.platformSessions()
    const row = (data?.sessions || []).find((item) => item.platform === actionPlatform.value)
    if (!row) return
    actionQr.value = String(row.qr_image || '')
    if (row.logged_in) {
      actionDone.value = true
      actionNote.value = t('chat.progress.actionLoginSuccess', { platform: actionPlatformName.value })
      stopActionPoll()
    }
  } catch {
    // 轮询失败保持现状（不是关键路径）
  }
}

let disposeLoginResult: (() => void) | null = null

const startActionPoll = () => {
  stopActionPoll()
  void refreshActionState()
  actionPollTimer = setInterval(() => void refreshActionState(), 5000)
  if (!disposeLoginResult && desktopBridge?.onPlatformLoginResult) {
    disposeLoginResult = desktopBridge.onPlatformLoginResult((payload) => {
      if (String(payload?.platform || '') !== actionPlatform.value) return
      stopActionPoll()
      if (payload?.logged_in) {
        actionDone.value = true
        actionQr.value = ''
        actionNote.value = t('chat.progress.actionLoginSuccess', {
          platform: actionPlatformName.value,
        })
      } else if (payload?.reason === 'window_closed') {
        actionQr.value = ''
        actionNote.value = t('chat.progress.actionLoginClosed')
      }
    })
  }
}

const canRunAction = computed(
  () => actionType.value === 'platform_login' && Boolean(desktopBridge?.platformLogin),
)

onUnmounted(() => {
  stopActionPoll()
  if (disposeLoginResult) disposeLoginResult()
  disposeLoginResult = null
})

const runUserAction = async () => {
  if (!canRunAction.value || actionBusy.value) return
  actionBusy.value = true
  actionNote.value = t('chat.progress.actionLoginOpening')
  // 非阻塞打开：窗口在后台跑，二维码与登录结果都由轮询感知——阻塞式返回会让
  // 「卡片里显示二维码」永远来不及（用户扫码期间卡片拿不到任何信息）。
  startActionPoll()
  try {
    const result = await desktopBridge!.platformLogin!(actionPlatform.value, { wait: false })
    if (!result?.ok) {
      actionNote.value =
        result?.reason === 'window_closed'
          ? t('chat.progress.actionLoginClosed')
          : t('chat.progress.actionLoginFailed', { reason: result?.reason || 'unknown' })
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
    :summary="String(payload.summary || '')"
    :status="status"
    :duration-ms="Number(payload.duration_ms || 0)"
    :collapsible="hasTechnicalBody || actionType !== ''"
    :default-open="actionType !== ''"
    data-test="chat-tool-call-card"
  >
    <template #icon>
      <component :is="iconComponent" />
    </template>
    <template #extra>
      <span v-if="batchLabel" class="chat-tool-call__batch">{{ batchLabel }}</span>
    </template>
    <div
      v-if="actionType === 'clarify'"
      class="chat-tool-call__clarify"
      data-test="chat-tool-call-clarify"
    >
      <!-- 澄清问题由模型生成，可能包含列表/代码/多行：按 Markdown 渲染；
           选项按钮是用户点选的动作文本，保持纯文本（避免把 `**` 等当成格式）。 -->
      <MarkdownContent
        v-if="clarifyQuestion"
        :content="clarifyQuestion"
        variant="compact"
        class="chat-tool-call__clarify-question"
        data-test="chat-tool-call-clarify-question"
      />
      <p v-else class="chat-tool-call__clarify-question">
        {{ t('chat.narration.ask') }}
      </p>
      <div v-if="clarifyOptions.length" class="chat-tool-call__clarify-options">
        <button
          v-for="option in clarifyOptions"
          :key="option"
          type="button"
          class="chat-tool-call__clarify-option"
          @click="emit('send', option)"
        >
          {{ option }}
        </button>
      </div>
      <p v-else class="chat-tool-call__clarify-hint">
        {{ t('chat.progress.clarifyFreeText') }}
      </p>
    </div>
    <div
      v-else-if="actionType === 'platform_login'"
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
      <img
        v-if="actionQr && !actionDone"
        :src="actionQr"
        class="chat-tool-call__action-qr"
        data-test="chat-tool-call-qr"
        :alt="t('chat.progress.actionLoginQrAlt')"
      />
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

.chat-tool-call__batch {
  font-size: 11px;
  color: var(--aicss-muted);
}

.chat-tool-call__clarify {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 6px;
  padding: 10px 12px;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
  color: var(--aicss-text);
  font-size: 13px;
}

.chat-tool-call__clarify-question {
  margin: 0;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

/* 紧凑卡内沿用正文色与 13px 字号（markdown-body 默认 14px !important） */
.chat-tool-call__clarify-question :deep(.markdown-body) {
  color: inherit;
  font-size: 13px !important;
  line-height: 1.55;
}

.chat-tool-call__clarify-question :deep(.markdown-body > :first-child) {
  margin-top: 0;
}

.chat-tool-call__clarify-question :deep(.markdown-body > :last-child) {
  margin-bottom: 0;
}

.chat-tool-call__clarify-options {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.chat-tool-call__clarify-option {
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  color: var(--aicss-text);
  border-radius: 999px;
  padding: 5px 12px;
  font-size: 12.5px;
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease;
}

.chat-tool-call__clarify-option:hover {
  border-color: var(--aicss-accent);
  color: var(--aicss-accent-text);
}

.chat-tool-call__clarify-hint {
  margin: 0;
  color: var(--aicss-muted);
  font-size: 12px;
}

.chat-tool-call__action-text {
  flex: 1 1 auto;
  min-width: 160px;
}

.chat-tool-call__action-qr {
  flex: 1 1 100%;
  width: 180px;
  max-width: 60%;
  margin: 0 auto;
  border-radius: var(--aicss-radius-sm, 8px);
  background: #fff;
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
