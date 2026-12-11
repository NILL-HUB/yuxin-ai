<script setup lang="ts">
/**
 * 浏览器会话作业面（右侧工作台）。
 *
 * 浏览器自动化不再只把过程写在对话里：工具结果携带
 * `workbench={type:"browser_session", id:<conversation_id>}` 时，工作台打开本面板，
 * 轮询后端读取当前页面画面。这样用户在「小钰操作网页」时能直接看到登录页/验证码/
 * 表单状态，而不是只有一行「浏览器自动化运行中」。
 *
 * 交互边界（2026-11-02）：
 * - 画面轮询只读；手动导航/后退/刷新通过会话 action 接口复用同一个 worker 会话，
 *   不新建第二套浏览器执行链，也不经过 Agent 审批（用户本人操作自己的浏览器）。
 * - 会话归属由后端 BrowserSessionService 校验，前端不持有跨会话的浏览器画面；
 * - 没有会话时明确显示「已结束」，不会因为轮询而新建浏览器。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppTag from '@/shared/components/AppTag.vue'
import {
  executeBrowserSessionAction,
  closeBrowserSession,
  getBrowserSessionSnapshot,
  getBrowserSessionHandoff,
  continueBrowserSessionHandoff,
  type BrowserSessionHandoff,
  type BrowserSessionSnapshot,
} from '@/shared/services/browser-session'
import type { WorkbenchPayload } from '@/shared/views/workbench'

const props = defineProps<{ payload: WorkbenchPayload }>()
const { t } = useI18n()

const POLL_INTERVAL_MS = 2000

const snapshot = ref<BrowserSessionSnapshot | null>(null)
const handoff = ref<BrowserSessionHandoff | null>(null)
const handoffBusy = ref(false)
const loading = ref(false)
const actionBusy = ref(false)
const closing = ref(false)
const errorText = ref('')
const urlDraft = ref('')
const urlFocused = ref(false)
const keyboardDraft = ref('')
const activeTab = ref('')
const fitMode = ref<'fit' | 'actual'>('fit')
const expanded = ref(false)
const lastUpdated = ref(0)
// no_session 是终态：停止轮询，避免会话结束后每 2s 仍打一次后端；临时网络错误继续重试。
const sessionGone = ref(false)
let pollTimer: ReturnType<typeof setTimeout> | null = null
let unmounted = false

const sessionId = computed(() => String(props.payload.id || '').trim())
const deviceId = computed(() => String(props.payload.device_id || '').trim())
const imageUrl = computed(() => String(snapshot.value?.image_data_url || ''))
const pageUrl = computed(
  () => String(snapshot.value?.url || props.payload.url || '').trim(),
)
const pageTitle = computed(
  () => String(snapshot.value?.title || props.payload.title || '').trim(),
)
const policyReadOnly = computed(() => Boolean(snapshot.value?.policy?.read_only))
const policyOrigins = computed(
  () => snapshot.value?.policy?.allowed_origins || [],
)
const ended = computed(
  () => sessionGone.value || snapshot.value?.error_code === 'no_session',
)
const lastUpdatedLabel = computed(() =>
  lastUpdated.value
    ? t('workbench.browserSession.lastUpdated', {
        time: new Date(lastUpdated.value).toLocaleTimeString(),
      })
    : '',
)

const stopPolling = () => {
  if (pollTimer) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
}

const schedulePoll = () => {
  stopPolling()
  if (unmounted) return
  pollTimer = setTimeout(() => {
    void refresh()
  }, POLL_INTERVAL_MS)
}

const refresh = async () => {
  if (!sessionId.value || loading.value) {
    schedulePoll()
    return
  }
  loading.value = true
  try {
    const [data, handoffData] = await Promise.all([
      getBrowserSessionSnapshot(sessionId.value, deviceId.value, activeTab.value),
      getBrowserSessionHandoff(sessionId.value).catch(() => null),
    ])
    handoff.value = handoffData?.active ? handoffData : null
    snapshot.value = data
    if (data.ok) {
      const nextTab = String(data.tab || '').trim()
      if (nextTab) activeTab.value = nextTab
      errorText.value = ''
      sessionGone.value = false
      lastUpdated.value = Date.now()
      if (!urlFocused.value) urlDraft.value = pageUrl.value
    } else {
      if (data.error) errorText.value = data.error
      if (data.error_code === 'no_session') sessionGone.value = true
    }
  } catch (error) {
    // 404：会话不存在/不属于当前账号，属于终态，停止轮询；其余（网络抖动）继续重试
    const status = Number((error as { status?: number } | null)?.status || 0)
    if (status === 404) {
      sessionGone.value = true
      errorText.value = t('workbench.browserSession.ended')
    } else {
      errorText.value = t('workbench.browserSession.loadFailed')
    }
  } finally {
    loading.value = false
    if (sessionGone.value) {
      stopPolling()
    } else if (document.visibilityState === 'visible') {
      schedulePoll()
    } else {
      stopPolling()
    }
  }
}

const runAction = async (
  action: 'navigate' | 'back' | 'reload',
  url = '',
) => {
  if (!sessionId.value || actionBusy.value || sessionGone.value) return
  actionBusy.value = true
  try {
    const result = await executeBrowserSessionAction(
      sessionId.value,
      { action, url, tab: activeTab.value },
      deviceId.value,
    )
    if (!result.ok) {
      Message.warning(result.error || t('workbench.browserSession.actionFailed'))
    }
    await refresh()
  } catch {
    Message.warning(t('workbench.browserSession.actionFailed'))
  } finally {
    actionBusy.value = false
  }
}

const runManualAction = async (payload: {
  action: 'click_xy' | 'type_text' | 'press_key'
  x?: number
  y?: number
  text?: string
  key?: string
}) => {
  if (!sessionId.value || actionBusy.value || sessionGone.value) return
  actionBusy.value = true
  try {
    const result = await executeBrowserSessionAction(
      sessionId.value,
      { ...payload, tab: activeTab.value },
      deviceId.value,
    )
    if (!result.ok) {
      Message.warning(result.error || t('workbench.browserSession.actionFailed'))
    }
    await refresh()
  } catch {
    Message.warning(t('workbench.browserSession.actionFailed'))
  } finally {
    actionBusy.value = false
  }
}

const handleStageClick = (event: MouseEvent) => {
  const image = event.currentTarget as HTMLImageElement | null
  if (!image || !imageUrl.value) return
  const viewportWidth = snapshot.value?.width || 1280
  const viewportHeight = snapshot.value?.height || 800
  const displayedWidth = image.clientWidth || viewportWidth
  const displayedHeight = image.clientHeight || viewportHeight
  // 截图按比例缩放显示：把点击位置换回 viewport 像素，worker 才能点中。
  const x = Math.round((event.offsetX / displayedWidth) * viewportWidth)
  const y = Math.round((event.offsetY / displayedHeight) * viewportHeight)
  void runManualAction({
    action: 'click_xy',
    x: Math.max(0, Math.min(viewportWidth - 1, x)),
    y: Math.max(0, Math.min(viewportHeight - 1, y)),
  })
}

const handleTypeText = () => {
  const text = keyboardDraft.value
  if (!text) return
  void runManualAction({ action: 'type_text', text })
  keyboardDraft.value = ''
}

const handlePressKey = (keyName: string) => {
  void runManualAction({ action: 'press_key', key: keyName })
}

const handleContinueHandoff = async () => {
  if (!sessionId.value || handoffBusy.value || sessionGone.value) return
  handoffBusy.value = true
  try {
    const result = await continueBrowserSessionHandoff(sessionId.value)
    if (!result.ok) {
      Message.warning(result.error || t('workbench.browserSession.handoffFailed'))
    }
    await refresh()
  } catch {
    Message.warning(t('workbench.browserSession.handoffFailed'))
  } finally {
    handoffBusy.value = false
  }
}

const handleSelectTab = (tabId: string) => {
  if (!tabId || tabId === activeTab.value) return
  activeTab.value = tabId
  void refresh()
}

const handleBack = () => void runAction('back')
const handleReload = () => void runAction('reload')
const handleGo = () => {
  const target = urlDraft.value.trim()
  if (!target) return
  void runAction('navigate', target)
}

const toggleFitMode = () => {
  fitMode.value = fitMode.value === 'fit' ? 'actual' : 'fit'
}

const toggleExpanded = () => {
  expanded.value = !expanded.value
}

const handleClose = async () => {
  if (!sessionId.value || closing.value) return
  closing.value = true
  try {
    const result = await closeBrowserSession(sessionId.value, deviceId.value)
    if (result.ok) {
      snapshot.value = null
      errorText.value = t('workbench.browserSession.closed')
      sessionGone.value = true
      stopPolling()
      Message.success(t('workbench.browserSession.closed'))
    } else {
      Message.warning(result.error || t('workbench.browserSession.closeFailed'))
    }
  } catch {
    Message.warning(t('workbench.browserSession.closeFailed'))
  } finally {
    closing.value = false
  }
}

const onVisibilityChange = () => {
  if (document.visibilityState === 'visible') {
    void refresh()
  } else {
    stopPolling()
  }
}

const onKeydown = (event: KeyboardEvent) => {
  if (event.key === 'Escape' && expanded.value) {
    expanded.value = false
  }
}

watch(pageUrl, (value) => {
  if (!urlFocused.value) urlDraft.value = value
})

onMounted(() => {
  void refresh()
  document.addEventListener('visibilitychange', onVisibilityChange)
  window.addEventListener('keydown', onKeydown)
})

onBeforeUnmount(() => {
  unmounted = true
  stopPolling()
  document.removeEventListener('visibilitychange', onVisibilityChange)
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <div class="wb-browser" :class="{ 'wb-browser--expanded': expanded }">
    <div class="wb-browser__bar">
      <div class="wb-browser__meta">
        <span class="wb-browser__title" :title="pageTitle">
          {{ pageTitle || t('workbench.browserSession.untitled') }}
        </span>
        <span v-if="lastUpdatedLabel" class="wb-browser__updated">
          {{ lastUpdatedLabel }}
        </span>
      </div>
      <div class="wb-browser__actions">
        <AppTag v-if="policyReadOnly" variant="warning">
          {{ t('workbench.browserSession.readOnly') }}
        </AppTag>
        <AppTag
          v-else-if="policyOrigins.length"
          variant="info"
          :title="policyOrigins.join(', ')"
        >
          {{ t('workbench.browserSession.originRestricted') }}
        </AppTag>
        <AppButton
          variant="ghost"
          size="small"
          icon-only
          :title="fitMode === 'fit' ? t('workbench.browserSession.actual') : t('workbench.browserSession.fit')"
          @click="toggleFitMode"
        >
          <template #icon><icon-swap /></template>
        </AppButton>
        <AppButton
          variant="ghost"
          size="small"
          icon-only
          :title="expanded ? t('workbench.browserSession.collapse') : t('workbench.browserSession.expand')"
          @click="toggleExpanded"
        >
          <template #icon><icon-expand /></template>
        </AppButton>
        <AppButton
          variant="ghost"
          size="small"
          icon-only
          :loading="closing"
          :disabled="!sessionId || ended"
          :title="t('workbench.browserSession.close')"
          @click="handleClose"
        >
          <template #icon><icon-close /></template>
        </AppButton>
      </div>
    </div>

    <div class="wb-browser__toolbar">
      <AppButton
        variant="ghost"
        size="small"
        icon-only
        :disabled="actionBusy || ended"
        :title="t('workbench.browserSession.back')"
        @click="handleBack"
      >
        <template #icon><icon-left /></template>
      </AppButton>
      <AppButton
        variant="ghost"
        size="small"
        icon-only
        :loading="loading"
        :disabled="actionBusy || ended"
        :title="t('workbench.browserSession.reload')"
        @click="handleReload"
      >
        <template #icon><icon-refresh /></template>
      </AppButton>
      <a-input
        v-model="urlDraft"
        size="small"
        allow-clear
        :placeholder="t('workbench.browserSession.urlPlaceholder')"
        class="wb-browser__url-input"
        @focus="urlFocused = true"
        @blur="urlFocused = false"
        @press-enter="handleGo"
      />
      <AppButton
        variant="outline"
        size="small"
        :loading="actionBusy"
        :disabled="!urlDraft.trim() || ended"
        @click="handleGo"
      >
        {{ t('workbench.browserSession.go') }}
      </AppButton>
    </div>

    <div v-if="(snapshot?.tabs?.length || 0) > 1" class="wb-browser__tabs">
      <button
        v-for="tab in snapshot?.tabs || []"
        :key="tab.id"
        type="button"
        class="wb-browser__tab"
        :class="{ 'wb-browser__tab--active': tab.id === activeTab }"
        :title="tab.url || tab.id"
        @click="handleSelectTab(tab.id)"
      >
        {{ tab.title || tab.id }}
      </button>
    </div>

    <div v-if="handoff?.active" class="wb-browser__handoff">
      <div class="wb-browser__handoff-copy">
        <span class="wb-browser__handoff-title">
          {{ t('workbench.browserSession.handoffTitle') }}
        </span>
        <span class="wb-browser__handoff-hint">
          {{ handoff.reason || t('workbench.browserSession.handoffHint') }}
        </span>
      </div>
      <AppButton
        variant="primary"
        size="small"
        data-testid="browser-handoff-continue"
        :loading="handoffBusy"
        @click="handleContinueHandoff"
      >
        {{ t('workbench.browserSession.continue') }}
      </AppButton>
    </div>

    <div v-if="imageUrl && !ended" class="wb-browser__interact">
      <a-input
        v-model="keyboardDraft"
        size="small"
        allow-clear
        :placeholder="t('workbench.browserSession.typePlaceholder')"
        class="wb-browser__interact-input"
        @press-enter="handleTypeText"
      />
      <AppButton
        variant="outline"
        size="small"
        :loading="actionBusy"
        :disabled="!keyboardDraft.trim()"
        @click="handleTypeText"
      >
        {{ t('workbench.browserSession.send') }}
      </AppButton>
      <AppButton
        v-for="keyName in ['Enter', 'Escape', 'Tab']"
        :key="keyName"
        variant="ghost"
        size="small"
        :title="t('workbench.browserSession.pressKey', { key: keyName })"
        :disabled="actionBusy"
        @click="handlePressKey(keyName)"
      >
        {{ keyName }}
      </AppButton>
    </div>

    <div class="wb-browser__stage">
      <img
        v-if="imageUrl"
        :src="imageUrl"
        class="wb-browser__image"
        :class="{ 'wb-browser__image--actual': fitMode === 'actual' }"
        :alt="t('workbench.browserSession.screenshotAlt')"
        :title="t('workbench.browserSession.clickHint')"
        @click="handleStageClick"
      />
      <div v-else class="wb-browser__empty">
        <p class="wb-browser__empty-title">
          {{
            ended
              ? t('workbench.browserSession.ended')
              : t('workbench.browserSession.waiting')
          }}
        </p>
        <p v-if="errorText" class="wb-browser__empty-hint">{{ errorText }}</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.wb-browser {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.wb-browser--expanded {
  position: fixed;
  inset: 12px;
  z-index: 80;
  height: auto;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius);
  background: var(--aicss-surface);
  box-shadow: var(--aicss-shadow-elevated);
}

.wb-browser__bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-bottom: 1px solid var(--aicss-border);
  flex: none;
}

.wb-browser__meta {
  display: flex;
  flex-direction: column;
  min-width: 0;
  flex: 1;
  gap: 2px;
}

.wb-browser__title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--aicss-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wb-browser__updated {
  font-size: 10.5px;
  color: var(--aicss-muted);
}

.wb-browser__actions {
  display: flex;
  gap: 4px;
  flex: none;
}

.wb-browser__toolbar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--aicss-border);
  flex: none;
}

.wb-browser__url-input {
  flex: 1;
  min-width: 0;
}

.wb-browser__tabs {
  display: flex;
  gap: 4px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--aicss-border);
  overflow-x: auto;
  flex: none;
}

.wb-browser__tab {
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 2px 8px;
  border-radius: 6px;
  border: 1px solid var(--aicss-border);
  background: transparent;
  color: var(--aicss-muted);
  font-size: 11.5px;
  cursor: pointer;
}

.wb-browser__tab--active {
  color: var(--aicss-text);
  border-color: var(--aicss-accent);
  background: var(--aicss-surface-2);
}

.wb-browser__handoff {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-bottom: 1px solid var(--aicss-border);
  border-left: 3px solid var(--aicss-accent);
  background: var(--aicss-surface-2);
  flex: none;
}

.wb-browser__handoff-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  flex: 1;
}

.wb-browser__handoff-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--aicss-text);
}

.wb-browser__handoff-hint {
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--aicss-muted);
}

.wb-browser__interact {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--aicss-border);
  flex: none;
}

.wb-browser__interact-input {
  flex: 1;
  min-width: 0;
}

.wb-browser__image {
  cursor: crosshair;
}

.wb-browser__stage {
  flex: 1;
  min-height: 0;
  overflow: auto;
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding: 10px;
  background: var(--aicss-surface-2);
}

.wb-browser__image {
  display: block;
  width: 100%;
  height: auto;
  border-radius: 6px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
}

.wb-browser__image--actual {
  width: auto;
  max-width: none;
}

.wb-browser__empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 40px 16px;
  text-align: center;
}

.wb-browser__empty-title {
  margin: 0;
  font-size: 12.5px;
  color: var(--aicss-text-2);
}

.wb-browser__empty-hint {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--aicss-muted);
}
</style>
