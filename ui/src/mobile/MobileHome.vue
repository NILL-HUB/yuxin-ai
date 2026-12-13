<template>
  <div class="mh">
    <header class="mh__top">
      <div class="mh__brand">
        <span class="mh__mark">钰</span>
        <span class="mh__name">{{ t('mobile.home.brand') }}</span>
      </div>
      <div class="mh__actions">
        <button type="button" class="mh__pill" @click="go('/m/chat')">
          <icon-message />
          <span>{{ t('mobile.home.sessions') }}</span>
          <span v-if="conversationCount > 0" class="mh__count">
            {{ conversationCount > 99 ? '99+' : conversationCount }}
          </span>
        </button>
        <button
          v-if="badgeCount > 0"
          type="button"
          class="mh__bell"
          :aria-label="t('mobile.home.approvals')"
          @click="go('/m/approvals')"
        >
          <icon-notification />
          <span class="mh__badge">{{ badgeCount > 99 ? '99+' : badgeCount }}</span>
        </button>
        <button type="button" class="mh__avatar" @click="go('/m/mine')">
          {{ initial }}
        </button>
      </div>
    </header>

    <main class="mh__body">
      <p class="mh__hello">{{ t('mobile.home.hello', { name: displayName }) }}</p>
      <h1 class="mh__title">
        {{ t('mobile.home.title') }}<span>{{ t('mobile.home.titleAccent') }}</span>
      </h1>

      <p v-if="routing" class="mh__routing">{{ t('mobile.home.routing') }}</p>

      <div v-if="voiceMode === 'recording' || voiceMode === 'locked'" class="mh__rec">
        <!-- 取消落点：指针真的滑到胶囊上才取消（不再按上滑距离判定，避免误触） -->
        <button
          v-if="voiceMode === 'recording'"
          ref="cancelPillEl"
          type="button"
          class="mh__cancel"
          :class="{ 'is-active': gesture === 'cancel' }"
          @click="abortRecording"
        >
          <span class="mh__cancel-x" aria-hidden="true">
            <svg
              viewBox="0 0 24 24"
              width="12"
              height="12"
              fill="none"
              stroke="currentColor"
              stroke-width="2.6"
              stroke-linecap="round"
            >
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </span>
          <span class="mh__cancel-text">
            {{
              gesture === 'cancel'
                ? t('mobile.home.releaseToCancel')
                : t('mobile.home.slideUpToCancel')
            }}
          </span>
        </button>

        <div class="mh__wave" aria-hidden="true">
          <i
            v-for="bar in 9"
            :key="bar"
            :style="{
              height: `${12 + ((bar * 7) % 34)}px`,
              '--wave-dur': `${0.62 + ((bar * 3) % 5) * 0.12}s`,
              '--wave-delay': `${(bar % 5) * 0.09}s`,
            }"
          />
        </div>
        <p v-if="voiceMode === 'locked'" class="mh__lock-hint">
          <span class="mh__lock-dot" aria-hidden="true" />
          {{ t('mobile.home.lockHint') }}
        </p>
        <p v-else>{{ t('mobile.home.listening') }}</p>

        <!-- 左右落点：滑过 90px 才点亮，松手生效 -->
        <div v-if="voiceMode === 'recording'" class="mh__sides">
          <span class="mh__side" :class="{ 'is-on': gesture === 'live' }">
            <i class="mh__side-arrow" aria-hidden="true">←</i>
            {{ t('mobile.home.trackLive') }}
          </span>
          <span class="mh__side" :class="{ 'is-on': gesture === 'lock' }">
            {{ t('mobile.home.trackLock') }}
            <i class="mh__side-arrow" aria-hidden="true">→</i>
          </span>
        </div>
        <div v-else class="mh__lock-actions">
          <button type="button" class="mh__lock-cancel" @click="abortRecording">
            {{ t('mobile.home.cancelRecording') }}
          </button>
          <button type="button" class="mh__lock-finish" @click="finishRecording(true)">
            {{ t('mobile.home.lockFinish') }}
          </button>
        </div>
      </div>
      <template v-else>
        <button
          type="button"
          class="mh__mic"
          :disabled="routing"
          @pointerdown.prevent="onPressStart"
          @contextmenu.prevent
        >
          <svg
            viewBox="0 0 24 24"
            width="26"
            height="26"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <rect x="9" y="3" width="6" height="11" rx="3" />
            <path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3" />
          </svg>
        </button>
        <p class="mh__mic-hint">{{ t('mobile.home.holdToTalk') }}</p>
      </template>

      <div
        v-if="typing && voiceMode === 'idle' && attachmentCount > 0"
        class="mh__attachments"
      >
        <span v-if="imageUrls.length" class="mh__attach-chip">
          {{ t('chat.composer.attachmentKindImage') }} ×{{ imageUrls.length }}
          <button
            type="button"
            class="mh__attach-x"
            :aria-label="t('chat.composer.removeImage')"
            @click="clearImages"
          >×</button>
        </span>
        <span v-if="audioUrls.length" class="mh__attach-chip">
          {{ t('chat.composer.attachmentKindAudio') }} ×{{ audioUrls.length }}
          <button
            type="button"
            class="mh__attach-x"
            :aria-label="t('chat.composer.removeAudio')"
            @click="clearAudio"
          >×</button>
        </span>
        <span v-if="videoUrls.length" class="mh__attach-chip">
          {{ t('chat.composer.attachmentKindVideo') }} ×{{ videoUrls.length }}
          <button
            type="button"
            class="mh__attach-x"
            :aria-label="t('chat.composer.removeVideo')"
            @click="clearVideo"
          >×</button>
        </span>
        <span
          v-for="(name, index) in documentNames"
          :key="`${name}-${index}`"
          class="mh__attach-chip"
        >
          <span class="mh__attach-name">{{ name }}</span>
          <button
            type="button"
            class="mh__attach-x"
            :aria-label="t('chat.composer.removeDocument')"
            @click="removeDocument(index)"
          >×</button>
        </span>
      </div>

      <form
        v-if="typing && voiceMode === 'idle'"
        class="mh__composer"
        @submit.prevent="submitText"
      >
        <button
          type="button"
          class="mh__attach"
          :aria-label="t('chat.composer.uploadAttachment')"
          :disabled="routing || uploadLoading"
          @click="triggerFileInput"
        >
          <svg
            v-if="!uploadLoading"
            viewBox="0 0 24 24"
            width="20"
            height="20"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            aria-hidden="true"
          >
            <path d="M12 5v14M5 12h14" />
          </svg>
          <svg
            v-else
            class="animate-spin"
            viewBox="0 0 24 24"
            width="20"
            height="20"
            fill="none"
            aria-hidden="true"
          >
            <circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2" opacity="0.25" />
            <path
              d="M21 12a9 9 0 0 0-9-9"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              opacity="0.9"
            />
          </svg>
        </button>
        <input
          ref="fileInput"
          type="file"
          multiple
          class="m-hidden"
          @change="onAttachmentChange"
        />
        <textarea
          ref="composerEl"
          v-model="draft"
          rows="1"
          :placeholder="t('mobile.home.placeholder')"
          :disabled="routing"
          enterkeyhint="send"
          @input="autoResizeComposer"
          @keydown.enter.exact.prevent="submitText"
        ></textarea>
        <button
          type="submit"
          class="mh__send"
          :disabled="(!draft.trim() && attachmentCount === 0) || routing || uploadLoading"
          :aria-label="t('mobile.home.send')"
        >
          <svg
            viewBox="0 0 24 24"
            width="18"
            height="18"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M12 19V5M6 11l6-6 6 6" />
          </svg>
        </button>
      </form>
      <button
        v-else-if="voiceMode === 'idle'"
        type="button"
        class="mh__kb"
        @click="focusTyping"
      >
        <svg
          viewBox="0 0 24 24"
          width="15"
          height="15"
          fill="none"
          stroke="currentColor"
          stroke-width="1.7"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <rect x="3" y="6.5" width="18" height="11" rx="2.4" />
          <path d="M7 10h.01M11 10h.01M15 10h.01M7 13.4h.01M11 13.4h6" />
        </svg>
        {{ t('mobile.home.typing') }}
      </button>

      <p class="mh__hint">{{ t('mobile.home.hint') }}</p>

      <div v-if="candidates.length" class="mh__clarify">
        <p class="mh__clarify-title">{{ t('mobile.home.clarifyTitle') }}</p>
        <button
          v-for="item in candidates"
          :key="item.conversation_id"
          type="button"
          class="mh__cand"
          @click="pickCandidate(item)"
        >
          <span class="mh__cand-main">
            <span class="mh__cand-title">{{ item.title || t('mobile.home.untitled') }}</span>
            <span class="mh__cand-sub">{{ item.summary }}</span>
          </span>
          <icon-right class="mh__chev" />
        </button>
        <button type="button" class="mh__none" @click="startNewFromClarify">
          {{ t('mobile.home.noneOfThem') }}
        </button>
      </div>
    </main>

    <div v-if="voiceMode === 'live'" class="mh__live">
      <div class="mh__live-head">
        <span class="mh__live-title">{{ t('mobile.home.liveTitle') }}</span>
        <button type="button" class="mh__live-close" @click="exitLive">
          {{ t('mobile.home.liveClose') }}
        </button>
      </div>
      <div class="mh__live-body">
        <RealtimeVoiceDock
          active
          @update:active="exitLive"
          @error="handleLiveError"
        />
        <p class="mh__live-hint">{{ t('mobile.home.liveHint') }}</p>
      </div>
    </div>

    <MobilePlacePicker v-model:visible="pickerVisible" @select="onPlaceSelected" />
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端极简首屏（对话优先）：
 * - 按住说话 / 打字 → `POST /assistant-agent/home-route` 判定路由；
 * - resume → 直达旧会话（草案经 `?draft=` 交给 MobileChat 自动发送）；
 * - new → 先选执行位置（MobilePlacePicker）再进入新会话；
 * - clarify → 内联候选卡，点选或「都不是」新开。
 */
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message, Modal } from '@arco-design/web-vue'
import {
  ensureInitialAppPermissions,
  openAppPermissionSettings,
  isNativeApp,
} from '@/shared/utils/app-permissions'
import AudioRecorder from 'js-audio-recorder'

import { useAccountStore } from '@/shared/stores/account'
import { homeRoute } from '@/shared/services/assistant-agent'
import { getConversationPlacements } from '@/shared/services/conversation'
import { useAudioToText } from '@/shared/hooks/use-audio'
import { useChatAttachments } from '@/shared/hooks/use-chat-attachments'
import {
  clearMobileAttachments,
  stageMobileAttachments,
} from './pending-mobile-attachments'

import RealtimeVoiceDock from '@/user/components/RealtimeVoiceDock.vue'
import { resolveVoiceGesture } from './voice-gesture'
import { useApprovalsLive } from '@/shared/hooks/use-approvals-live'
import MobilePlacePicker from './MobilePlacePicker.vue'

type RecorderLike = {
  start: () => Promise<void>
  stop: () => Promise<void>
  getWAVBlob: () => Blob
}

type HomeRouteCandidate = {
  conversation_id: string
  title: string
  summary: string
}

const router = useRouter()
const { t } = useI18n()
const accountStore = useAccountStore()
const { text: audioText, handleAudioToText } = useAudioToText()
const {
  attentionTotal: badgeCount,
  start: startApprovalsLive,
  stop: stopApprovalsLive,
} = useApprovalsLive()

type VoiceMode = 'idle' | 'recording' | 'locked' | 'live'

const draft = ref('')
const typing = ref(false)
const composerEl = ref<HTMLTextAreaElement | null>(null)
/** 输入框最大高度（px）：约 5~6 行，超出内部滚动（不撑破首屏布局） */
const COMPOSER_MAX_HEIGHT = 120
const routing = ref(false)
const voiceMode = ref<VoiceMode>('idle')
const gesture = ref<'none' | 'lock' | 'live' | 'cancel'>('none')
/** 取消胶囊 DOM：指针命中它的矩形热区才取消（而不是上滑距离）。 */
const cancelPillEl = ref<HTMLButtonElement | null>(null)
// 当前按住的手势指针：只跟随这一根手指（真机多指/滑动时忽略其它指针）
let activePointerId: number | null = null
const resetDrag = () => {
  gesture.value = 'none'
  activePointerId = null
}
const candidates = ref<HomeRouteCandidate[]>([])
const pickerVisible = ref(false)
const pendingText = ref('')
const conversationCount = ref(0)

// 首页「+」附件：上传执行复用 useChatAttachments（与对话页同一实现），
// 首页只负责选文件、展示已选附件和把结果交接给对话页。
const imageUrls = ref<string[]>([])
const audioUrls = ref<string[]>([])
const videoUrls = ref<string[]>([])
const documentKeys = ref<string[]>([])
const documentNames = ref<string[]>([])
const fileInput = ref<HTMLInputElement | null>(null)
const { uploadLoading, handleFiles: uploadAttachmentFiles } = useChatAttachments({
  imageUrls,
  audioUrls,
  videoUrls,
  documentKeys,
  documentNames,
  chunkedLargeDocuments: true,
  onUploadFailed: (file) => {
    Message.error(t('chat.composer.uploadFailedNamed', { name: file.name }))
  },
})
const attachmentCount = computed(
  () =>
    imageUrls.value.length +
    audioUrls.value.length +
    videoUrls.value.length +
    documentKeys.value.length,
)

let recorder: RecorderLike | null = null
let pressStartX = 0
let pressStartY = 0

const initial = computed(() => (accountStore.account.name || '?').trim().charAt(0))
const displayName = computed(
  () => accountStore.account.name || t('mobile.home.friend'),
)

const go = (path: string) => {
  void router.push(path)
}

const triggerFileInput = () => {
  if (routing.value || uploadLoading.value) return
  fileInput.value?.click()
}

const onAttachmentChange = async (event: Event) => {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length) return
  const { rejections } = await uploadAttachmentFiles(files)
  for (const reason of rejections) {
    if (reason.code === 'too_large') {
      Message.warning(
        t('chat.composer.fileTooLarge', { name: reason.name, limit: reason.limitMb }),
      )
      continue
    }
    if (reason.code === 'too_many') {
      const kindLabel = t(
        `chat.composer.attachmentKind${reason.kind.charAt(0).toUpperCase()}${reason.kind.slice(1)}`,
      )
      Message.warning(
        t('chat.composer.fileCountLimit', { kind: kindLabel, limit: reason.limit }),
      )
      continue
    }
    Message.warning(
      t('chat.composer.unsupportedType', {
        extension: reason.extension || t('common.status.unknown'),
      }),
    )
  }
}

const removeDocument = (index: number) => {
  documentKeys.value.splice(index, 1)
  documentNames.value.splice(index, 1)
}
const clearImages = () => {
  imageUrls.value = []
}
const clearAudio = () => {
  audioUrls.value = []
}
const clearVideo = () => {
  videoUrls.value = []
}

/** 只在实际跳转前交接附件；取消选位置时保留当前已选附件。 */
const stageAttachments = () => {
  if (attachmentCount.value === 0) {
    // 文本消息不应带上一次未消费的残留附件。
    clearMobileAttachments()
    return
  }
  stageMobileAttachments({
    imageUrls: imageUrls.value,
    audioUrls: audioUrls.value,
    videoUrls: videoUrls.value,
    documentKeys: documentKeys.value,
    documentNames: documentNames.value,
  })
}

/**
 * 输入框自适应高度：随内容增长，封顶 COMPOSER_MAX_HEIGHT 后内部滚动。
 *
 * 此前是单行 `<input>` + 胶囊固定高度：文字一多只能横向滚/看不见前文、删字只能
 * 慢慢退格（2026-12-11 用户实测）。textarea + 动态高度把「写长句」变成可读的
 * 多行编辑，同时保持首屏布局不被撑破。
 */
const autoResizeComposer = () => {
  const el = composerEl.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, COMPOSER_MAX_HEIGHT)}px`
  el.style.overflowY = el.scrollHeight > COMPOSER_MAX_HEIGHT ? 'auto' : 'hidden'
}

const focusTyping = async () => {
  typing.value = true
  await nextTick()
  autoResizeComposer()
  composerEl.value?.focus()
}

const submitText = () => {
  const text = draft.value.trim()
  if (
    (!text && attachmentCount.value === 0) ||
    routing.value ||
    uploadLoading.value
  ) {
    return
  }
  draft.value = ''
  void nextTick(autoResizeComposer)
  if (!text) {
    // 只发了附件：不调用 home-route（没有可路由文本），直接选执行位置。
    // 保留输入区（typing=true）：取消选择后附件 chips 仍可见、可继续操作。
    pendingText.value = ''
    pickerVisible.value = true
    return
  }
  typing.value = false
  void routeAndSend(text)
}

const routeAndSend = async (text: string) => {
  routing.value = true
  try {
    const response = await homeRoute(text)
    const data = response.data
    if (data.decision === 'resume' && data.conversation_id) {
      stageAttachments()
      void router.push({
        path: `/m/session/${data.conversation_id}`,
        query: { draft: text },
      })
      return
    }
    if (data.decision === 'clarify' && data.candidates?.length) {
      candidates.value = data.candidates
      pendingText.value = text
      return
    }
    pendingText.value = text
    pickerVisible.value = true
  } catch {
    // 路由失败不阻断发送：按新话题继续（与组件端同一降级口径），
    // 否则用户会卡在报错上、连消息都发不出去。
    pendingText.value = text
    pickerVisible.value = true
  } finally {
    routing.value = false
  }
}

const pickCandidate = (item: HomeRouteCandidate) => {
  const text = pendingText.value
  candidates.value = []
  pendingText.value = ''
  stageAttachments()
  void router.push({
    path: `/m/session/${item.conversation_id}`,
    query: text ? { draft: text } : {},
  })
}

const startNewFromClarify = () => {
  candidates.value = []
  pickerVisible.value = true
}

const onPlaceSelected = (payload: { type: 'cloud' | 'device'; deviceId: string }) => {
  const text = pendingText.value
  pendingText.value = ''
  const query: Record<string, string> = {}
  if (text) query.draft = text
  if (payload.type === 'device' && payload.deviceId) query.device_id = payload.deviceId
  stageAttachments()
  void router.push({ path: '/m/session/new', query })
}

const attachPressListeners = () => {
  // 非被动监听 + preventDefault：真机上手指横滑会触发页面滚动/下拉手势，
  // 浏览器随即派发 pointercancel 直接把录音掐断（2026-12-12 真机反馈）。
  // 配合按钮上的 touch-action:none 一起兜底，确保 move/up 始终收得到。
  window.addEventListener('pointermove', onPressMove, { passive: false })
  window.addEventListener('pointerup', onPressEnd)
  window.addEventListener('pointercancel', onPressCancel)
}

const detachPressListeners = () => {
  window.removeEventListener('pointermove', onPressMove)
  window.removeEventListener('pointerup', onPressEnd)
  window.removeEventListener('pointercancel', onPressCancel)
}

/**
 * 录音失败是否因「麦克风权限被拒」。
 *
 * js-audio-recorder 最终走 getUserMedia：权限被系统拒绝时抛 NotAllowedError /
 * PermissionDeniedError（部分厂商 WebView 抛 SecurityError）。这类失败**不会**
 * 再次弹系统授权框，必须引导用户去设置里手动开启。
 */
const isMicPermissionDenied = (err: unknown): boolean => {
  const name = String((err as { name?: string } | null)?.name || '')
  return (
    name === 'NotAllowedError' ||
    name === 'PermissionDeniedError' ||
    name === 'SecurityError'
  )
}

/**
 * 「麦克风权限未开启」引导：弹窗确认后直接跳系统设置页。
 *
 * 为什么不是一行 error 文案：Android 上权限被拒（尤其勾了「不再询问」）后，
 * 应用内再申请也不会弹窗，只有系统设置能改——文字提示用户不知道去哪点。
 */
const promptMicPermissionSettings = () => {
  Modal.confirm({
    title: t('mobile.home.micPermissionTitle'),
    content: t('mobile.home.micPermissionContent'),
    okText: t('mobile.home.micPermissionGo'),
    cancelText: t('common.cancel'),
    onOk: () => {
      void openAppPermissionSettings()
    },
  })
}

const onPressStart = async (event: PointerEvent) => {
  if (routing.value || voiceMode.value !== 'idle') return
  if (event.pointerType === 'mouse' && event.button !== 0) return
  activePointerId = event.pointerId
  pressStartX = event.clientX
  pressStartY = event.clientY
  gesture.value = 'none'
  // 指针捕获：手指滑出按钮范围（左右滑/上滑取消）时仍持续收到 move/up，
  // 不会因为离开元素而“断开”。
  try {
    ;(event.currentTarget as HTMLElement | null)?.setPointerCapture?.(event.pointerId)
  } catch {
    /* 部分旧 WebView 不支持，忽略 */
  }
  recorder = new AudioRecorder() as unknown as RecorderLike
  try {
    voiceMode.value = 'recording'
    attachPressListeners()
    await recorder.start()
  } catch (err) {
    detachPressListeners()
    voiceMode.value = 'idle'
    recorder = null
    // 权限被拒（App 里 = 系统麦克风权限未开）要给可操作指引：Android 拒绝后
    // getUserMedia 会一直失败且不再弹窗，只提示「检查权限」用户无从下手。
    const denied = isMicPermissionDenied(err)
    if (denied && isNativeApp()) {
      // 被拒后系统不再弹窗：必须给出可点的「去设置」，否则用户真的永远用不了
      promptMicPermissionSettings()
    } else {
      Message.error(
        t(denied ? 'mobile.home.recordPermissionDenied' : 'mobile.home.recordFailed'),
      )
    }
  }
}

/** 指针是否落在取消胶囊（含 12px 扩展热区）。 */
const isOverCancelPill = (event: PointerEvent) => {
  const rect = cancelPillEl.value?.getBoundingClientRect()
  if (!rect) return false
  const pad = 12
  return (
    event.clientX >= rect.left - pad &&
    event.clientX <= rect.right + pad &&
    event.clientY >= rect.top - pad &&
    event.clientY <= rect.bottom + pad
  )
}

/**
 * 按住后左滑=实时对话；右滑=锁定持续收听；指针滑到上方 ✕ 胶囊=取消。
 * 判定见 voice-gesture.ts（纯函数）；**不在拖动中切换模式**，松手时才执行，
 * 拖动过程只点亮落点/取消胶囊做反馈——2026-11-17 反馈“容易误触”后的收敛。
 */
const onPressMove = (event: PointerEvent) => {
  if (activePointerId !== null && event.pointerId !== activePointerId) return
  if (voiceMode.value !== 'recording') return
  if (event.cancelable) event.preventDefault()
  const dx = event.clientX - pressStartX
  const dy = event.clientY - pressStartY
  gesture.value = resolveVoiceGesture(dx, dy, isOverCancelPill(event))
}

const abortRecording = async () => {
  detachPressListeners()
  resetDrag()
  const current = recorder
  recorder = null
  if (current) {
    try {
      await current.stop()
    } catch {
      /* 丢弃录音失败不阻断 */
    }
  }
  if (voiceMode.value !== 'live') voiceMode.value = 'idle'
}

const finishRecording = async (send = true) => {
  detachPressListeners()
  resetDrag()
  const current = recorder
  recorder = null
  if (!current) {
    if (voiceMode.value !== 'live') voiceMode.value = 'idle'
    return
  }
  try {
    await current.stop()
    if (voiceMode.value !== 'live') voiceMode.value = 'idle'
    if (!send) return
    const blob = current.getWAVBlob()
    await handleAudioToText(blob)
    const text = String(audioText.value || '').trim()
    if (text) void routeAndSend(text)
  } catch {
    Message.error(t('mobile.home.recordFailed'))
  } finally {
    if (voiceMode.value !== 'live') voiceMode.value = 'idle'
  }
}

const onPressEnd = async (event: PointerEvent) => {
  if (activePointerId !== null && event.pointerId !== activePointerId) return
  detachPressListeners()
  activePointerId = null
  if (voiceMode.value !== 'recording') return
  const decided = gesture.value
  resetDrag()
  if (decided === 'cancel') {
    await abortRecording()
    Message.info(t('mobile.home.recordCancelled'))
    return
  }
  if (decided === 'lock') {
    voiceMode.value = 'locked'
    return
  }
  if (decided === 'live') {
    voiceMode.value = 'live'
    void abortRecording()
    return
  }
  await finishRecording(true)
}

const onPressCancel = async (event: PointerEvent) => {
  if (activePointerId !== null && event.pointerId !== activePointerId) return
  detachPressListeners()
  resetDrag()
  if (voiceMode.value !== 'recording') return
  await abortRecording()
}

const exitLive = () => {
  voiceMode.value = 'idle'
}

const handleLiveError = () => {
  voiceMode.value = 'idle'
  Message.error(t('mobile.home.recordFailed'))
}

onMounted(async () => {
  startApprovalsLive()
  // 首次进入 App 集中申请常用权限（麦克风用于按住说话/声纹，通知用于提醒）。
  // 放在首页挂载时而不是「用到才弹」：用户上下文清楚，且只弹一次（已拒绝的跳过，
  // 由下面的「去设置」引导兜底）。Android 不允许安装即授权，这是能做到的最省事形态。
  if (isNativeApp()) {
    void (async () => {
      const denied = await ensureInitialAppPermissions(['microphone', 'notifications'])
      if (denied.includes('microphone')) {
        promptMicPermissionSettings()
      }
    })()
  }
  try {
    const response = await getConversationPlacements()
    conversationCount.value = (response.data || []).reduce(
      (sum, item) => sum + (item.count || 0),
      0,
    )
  } catch {
    conversationCount.value = 0
  }
})

onUnmounted(() => {
  detachPressListeners()
  stopApprovalsLive()
  if (recorder) {
    try {
      void recorder.stop()
    } catch {
      /* 卸载时停止录音失败不阻断页面销毁 */
    }
    recorder = null
  }
})
</script>

<style scoped>
.mh {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: var(--aicss-bg);
}
.mh__top {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: calc(6px + env(safe-area-inset-top, 0px)) 16px 0;
}
.mh__brand {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}
.mh__mark {
  width: 26px;
  height: 26px;
  border-radius: 8px;
  background: var(--aicss-accent);
  color: var(--color-white);
  font-size: 11px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.mh__name {
  font-size: 15px;
  font-weight: 600;
  letter-spacing: -0.2px;
  color: var(--aicss-text);
}
.mh__actions {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 4px;
}
.mh__pill {
  appearance: none;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 32px;
  padding: 0 12px;
  border-radius: 999px;
  border: 1px solid var(--ios-card-border, color-mix(in srgb, var(--aicss-border) 90%, transparent));
  background: color-mix(in srgb, var(--aicss-surface) 58%, transparent);
  backdrop-filter: blur(16px) saturate(150%);
  -webkit-backdrop-filter: blur(16px) saturate(150%);
  color: var(--aicss-text-2);
  font-size: 13px;
  font-weight: 500;
  transition: transform 0.16s var(--m-ease-spring), background-color 0.16s ease;
}
.mh__pill:active {
  transform: scale(0.96);
  background: var(--aicss-surface-3);
}
.mh__count {
  color: var(--aicss-muted);
  font-weight: 600;
}
.mh__bell {
  appearance: none;
  cursor: pointer;
  position: relative;
  width: 36px;
  height: 36px;
  border-radius: 999px;
  border: 0;
  background: transparent;
  color: var(--aicss-text-2);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background-color 0.16s ease, transform 0.16s var(--m-ease-spring);
}
.mh__bell:active {
  background: var(--aicss-surface-2);
  transform: scale(0.94);
}
.mh__badge {
  position: absolute;
  top: -2px;
  right: -2px;
  min-width: 15px;
  height: 15px;
  padding: 0 4px;
  border-radius: 999px;
  background: var(--aicss-warning);
  color: var(--color-white);
  font-size: 9px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1.5px solid var(--aicss-bg);
}
.mh__avatar {
  appearance: none;
  cursor: pointer;
  width: 32px;
  height: 32px;
  margin-left: 2px;
  border-radius: 50%;
  border: 0;
  background: var(--aicss-accent);
  color: var(--color-white);
  font-size: 14px;
  font-weight: 600;
  transition: transform 0.16s var(--m-ease-spring);
}
.mh__avatar:active {
  transform: scale(0.94);
}
.mh__body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 0 24px calc(20px + env(safe-area-inset-bottom, 0px));
  text-align: center;
}
/* iOS 大标题（Large Title）：问候语小字 + 34px 标题 + 灰色副句 */
.mh__hello {
  margin: 0 0 4px;
  font-size: 15px;
  font-weight: 400;
  letter-spacing: -0.1px;
  color: var(--aicss-muted);
}
.mh__title {
  margin: 0 0 28px;
  font-size: 34px;
  font-weight: 700;
  letter-spacing: -0.8px;
  line-height: 1.12;
  color: var(--aicss-text);
}
.mh__title span {
  display: inline-block;
  margin-top: 2px;
  color: var(--aicss-muted);
  font-weight: 600;
}
.mh__routing {
  margin: -10px 0 14px;
  font-size: 11.5px;
  color: var(--aicss-accent-text);
}
.mh__mic {
  appearance: none;
  cursor: pointer;
  position: relative;
  margin-top: 72px;
  width: 92px;
  height: 92px;
  border-radius: 50%;
  border: 1.5px solid color-mix(in srgb, var(--aicss-accent) 52%, transparent);
  /* 非实心：淡 accent 内芯 + 清晰描边，浅色背景上轮廓与图标都看得清
     （之前的实心渐变 + 白色高光在浅色下反而糊成一团） */
  background: color-mix(in srgb, var(--aicss-accent) 9%, var(--aicss-surface));
  color: var(--aicss-accent);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  box-shadow:
    0 0 0 12px color-mix(in srgb, var(--aicss-accent) 4%, transparent),
    0 6px 18px color-mix(in srgb, var(--aicss-accent) 14%, transparent),
    inset 0 0 0 1px color-mix(in srgb, var(--aicss-accent) 7%, transparent);
  /* 真机按住录音：禁止浏览器把横滑/长按解释成滚动、文字选中或系统菜单，
     否则会派发 pointercancel 把录音直接掐断（2026-12-12 真机反馈） */
  touch-action: none;
  user-select: none;
  -webkit-user-select: none;
  -webkit-touch-callout: none;
  -webkit-tap-highlight-color: transparent;
  transition: transform 0.18s cubic-bezier(0.22, 0.61, 0.36, 1);
}
/* 待机脉冲：两层「实心渐变圆盘」从按钮内部中心向外扩散（内 → 外），错峰 1.2s。
   圆盘中心稍实、边缘渐隐，像水波一圈圈扩出去；起点在按钮内部（scale .5），
   视觉上明确是「从里面涌出来」而不是外面套环 */
.mh__mic::before,
.mh__mic::after {
  content: '';
  position: absolute;
  inset: -2px;
  border-radius: 50%;
  background: radial-gradient(
    circle,
    color-mix(in srgb, var(--aicss-accent) 40%, transparent) 0%,
    color-mix(in srgb, var(--aicss-accent) 20%, transparent) 48%,
    transparent 70%
  );
  opacity: 0;
  transform: scale(0.45);
  animation: mh-mic-ripple 2.2s cubic-bezier(0.25, 0.6, 0.3, 1) infinite;
  pointer-events: none;
}
.mh__mic::after {
  animation-delay: 1.1s;
}
@keyframes mh-mic-ripple {
  0% {
    transform: scale(0.45);
    opacity: 0.78;
  }
  50% {
    opacity: 0.3;
  }
  100% {
    transform: scale(1.9);
    opacity: 0;
  }
}
.mh__mic:active {
  transform: scale(0.95);
  border-color: color-mix(in srgb, var(--aicss-accent) 78%, transparent);
  background: color-mix(in srgb, var(--aicss-accent) 16%, var(--aicss-surface));
}
.mh__mic:disabled {
  opacity: 0.6;
}
.mh__mic:disabled::before,
.mh__mic:disabled::after {
  animation: none;
}
@media (prefers-reduced-motion: reduce) {
  .mh__mic::before,
  .mh__mic::after {
    animation: none;
    opacity: 0.16;
    transform: scale(1.45);
  }
}
.mh__mic-hint {
  margin: 12px 0 0;
  font-size: 12.5px;
  color: var(--aicss-muted);
}
.mh__rec {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 16px;
  width: min(88vw, 340px);
  margin-top: 56px;
  padding: 20px 18px 18px;
  border-radius: 28px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  box-shadow: var(--aicss-shadow-elevated);
  /* 录音态同样禁止滚动接管（拖动高亮/取消胶囊命中需要连续的 pointermove） */
  touch-action: none;
  animation: mh-rec-in 0.24s cubic-bezier(0.22, 0.61, 0.36, 1);
}
@keyframes mh-rec-in {
  from {
    opacity: 0;
    transform: translateY(12px) scale(0.98);
  }
  to {
    opacity: 1;
    transform: none;
  }
}
.mh__lock-hint {
  display: inline-flex;
  align-items: center;
  gap: 7px;
}
.mh__lock-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--aicss-accent);
  animation: mh-lock-dot 1.6s ease-in-out infinite;
}
@keyframes mh-lock-dot {
  0%,
  100% {
    transform: scale(0.8);
    opacity: 0.45;
  }
  50% {
    transform: scale(1.15);
    opacity: 1;
  }
}
@media (prefers-reduced-motion: reduce) {
  .mh__rec {
    animation: none;
  }
  .mh__lock-dot {
    animation: none;
  }
}
@media (max-height: 720px) {
  .mh__mic,
  .mh__rec {
    margin-top: 36px;
  }
}
.mh__rec p {
  margin: 0;
  font-size: 12px;
  color: var(--aicss-muted);
}
/* 取消落点（录音态）：按住后浮在上方，指针碰到才取消——上滑距离不再触发取消 */
.mh__cancel {
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 8px 16px 8px 10px;
  border-radius: 999px;
  border: 1px dashed color-mix(in srgb, var(--aicss-danger) 55%, transparent);
  background: var(--aicss-danger-soft);
  color: var(--aicss-danger);
  font: inherit;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition:
    transform 0.14s ease,
    background 0.14s ease,
    border-color 0.14s ease;
}
.mh__cancel-x {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: color-mix(in srgb, var(--aicss-danger) 18%, transparent);
}
.mh__cancel.is-active {
  transform: scale(1.06);
  border-style: solid;
  border-color: var(--aicss-danger);
  background: var(--aicss-danger);
  color: var(--color-white);
  box-shadow: 0 6px 18px color-mix(in srgb, var(--aicss-danger) 35%, transparent);
}
.mh__cancel.is-active .mh__cancel-x {
  background: color-mix(in srgb, var(--color-white) 24%, transparent);
}

/* 左右落点：两个独立胶囊（不再是浅灰长条），滑过 90px 点亮并带脉冲/箭头引导 */
.mh__sides {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 14px;
  margin-top: 8px;
}
.mh__side {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 10px 20px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  box-shadow: var(--aicss-shadow-card);
  color: var(--aicss-text-2);
  font-size: 13px;
  font-weight: 600;
  transition:
    color 0.16s ease,
    background 0.16s ease,
    border-color 0.16s ease,
    transform 0.16s ease,
    box-shadow 0.16s ease;
}
.mh__side-arrow {
  font-style: normal;
  font-size: 15px;
  font-weight: 800;
  opacity: 0.7;
  transition: opacity 0.16s ease;
}
.mh__side.is-on {
  color: var(--color-white);
  font-weight: 700;
  background: var(--aicss-accent);
  border-color: var(--aicss-accent);
  transform: scale(1.05);
  animation: mh-side-pulse 1.6s ease-in-out infinite;
}
.mh__side.is-on .mh__side-arrow {
  opacity: 1;
  animation: mh-side-nudge 0.9s ease-in-out infinite;
}
/* 箭头持续往外轻推，强化“还能继续往这个方向滑”的方向感 */
@keyframes mh-side-nudge {
  0%,
  100% {
    transform: translateX(0);
  }
  50% {
    transform: translateX(-4px);
  }
}
.mh__side.is-on:last-child .mh__side-arrow {
  animation-name: mh-side-nudge-right;
}
@keyframes mh-side-nudge-right {
  0%,
  100% {
    transform: translateX(0);
  }
  50% {
    transform: translateX(4px);
  }
}
@keyframes mh-side-pulse {
  0%,
  100% {
    box-shadow: 0 8px 20px color-mix(in srgb, var(--aicss-accent) 26%, transparent);
  }
  50% {
    box-shadow: 0 10px 26px color-mix(in srgb, var(--aicss-accent) 40%, transparent);
  }
}
@media (prefers-reduced-motion: reduce) {
  .mh__side.is-on,
  .mh__side.is-on .mh__side-arrow {
    animation: none;
  }
}

.mh__lock-actions {
  display: flex;
  gap: 8px;
  margin-top: 6px;
}
.mh__lock-cancel {
  appearance: none;
  height: 36px;
  padding: 0 14px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border-strong);
  background: var(--aicss-surface);
  color: var(--aicss-text-2);
  font-size: 12px;
  cursor: pointer;
}
.mh__lock-finish {
  appearance: none;
  height: 36px;
  padding: 0 16px;
  border-radius: 999px;
  border: 0;
  background: var(--aicss-accent);
  color: var(--color-white);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

/* 实时对话全屏层 */
.mh__live {
  position: fixed;
  inset: 0;
  z-index: 70;
  display: flex;
  flex-direction: column;
  padding: 12px 16px calc(20px + env(safe-area-inset-bottom, 0));
  background: var(--aicss-bg);
  color: var(--aicss-text);
}
.mh__live-head {
  display: flex;
  align-items: center;
  flex: 0 0 auto;
  padding: 4px 2px 10px;
}
.mh__live-title {
  font-size: 14px;
  font-weight: 700;
}
.mh__live-close {
  appearance: none;
  margin-left: auto;
  border: 0;
  background: transparent;
  color: var(--aicss-subtle);
  font-size: 12px;
  padding: 6px;
  cursor: pointer;
}
.mh__live-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 16px;
}
.mh__live-hint {
  margin: 0;
  text-align: center;
  font-size: 11px;
  color: var(--aicss-subtle);
}
.mh__wave {
  display: flex;
  align-items: center;
  gap: 4px;
  height: 46px;
}
.mh__wave i {
  width: 5px;
  border-radius: 999px;
  background: linear-gradient(
    180deg,
    color-mix(in srgb, var(--aicss-accent) 55%, var(--color-white)),
    var(--aicss-accent)
  );
  display: block;
  transform-origin: center;
  animation: mh-wave-bounce var(--wave-dur, 0.8s) ease-in-out infinite;
  animation-delay: var(--wave-delay, 0s);
}
@keyframes mh-wave-bounce {
  0%,
  100% {
    transform: scaleY(0.42);
    opacity: 0.55;
  }
  50% {
    transform: scaleY(1);
    opacity: 1;
  }
}
@media (prefers-reduced-motion: reduce) {
  .mh__wave i {
    animation: none;
  }
}
/* iOS 表单输入条：灰底胶囊，聚焦时强调色描边 */
.mh__kb {
  appearance: none;
  cursor: pointer;
  margin-top: 16px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 36px;
  padding: 0 16px;
  border-radius: 999px;
  border: 1px solid var(--ios-card-border, color-mix(in srgb, var(--aicss-border) 90%, transparent));
  background: color-mix(in srgb, var(--aicss-surface) 60%, transparent);
  backdrop-filter: blur(16px) saturate(150%);
  -webkit-backdrop-filter: blur(16px) saturate(150%);
  color: var(--aicss-muted);
  font-size: 14px;
  transition: transform 0.16s var(--m-ease-spring), background-color 0.16s ease;
}
.mh__kb:active {
  transform: scale(0.96);
  background: var(--aicss-surface-3);
}
.m-hidden {
  display: none;
}
.mh__attachments {
  width: 100%;
  max-width: 340px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 12px;
}
.mh__attach-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  max-width: 100%;
  padding: 3px 8px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  color: var(--aicss-text-2);
  font-size: 11.5px;
}
/* 文档名可截断，但移除按钮永远保留在可见区。 */
.mh__attach-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mh__attach-x {
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--aicss-muted);
  font-size: 14px;
  line-height: 1;
  padding: 0 2px;
  cursor: pointer;
}
.mh__attach {
  appearance: none;
  width: 34px;
  height: 34px;
  flex: 0 0 auto;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--aicss-muted);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}
.mh__attach:active {
  background: var(--aicss-surface-3);
}
.mh__attach:disabled {
  opacity: 0.5;
  cursor: default;
}
.mh__composer {
  margin-top: 16px;
  width: 100%;
  max-width: 340px;
  display: flex;
  align-items: flex-end;
  gap: 8px;
  padding: 8px 8px 8px 16px;
  background: var(--aicss-surface);
  border: 0;
  /* iOS 输入框：22 圆角 + hairline 外框 + 极轻投影 */
  border-radius: 22px;
  border: 1px solid var(--ios-card-border, color-mix(in srgb, var(--aicss-border) 90%, transparent));
  background: color-mix(in srgb, var(--aicss-surface) 78%, transparent);
  backdrop-filter: blur(20px) saturate(160%);
  -webkit-backdrop-filter: blur(20px) saturate(160%);
  box-shadow:
    0 1px 2px rgba(0, 0, 0, 0.04),
    0 8px 24px color-mix(in srgb, var(--aicss-accent) 8%, transparent);
  transition: box-shadow 0.18s ease;
}
.mh__composer:focus-within {
  box-shadow:
    0 0 0 1.5px color-mix(in srgb, var(--aicss-accent) 55%, transparent),
    0 8px 24px color-mix(in srgb, var(--aicss-accent) 8%, transparent);
}
.mh__composer textarea {
  flex: 1;
  min-width: 0;
  min-height: 20px;
  /* 上限由 autoResizeComposer 控制（120px 后内部滚动） */
  max-height: 120px;
  border: 0;
  outline: none;
  background: transparent;
  font-size: 16px;
  line-height: 1.5;
  color: var(--aicss-text);
  font-family: inherit;
  /* 禁用手动拖拽；高度由内容驱动 */
  resize: none;
  overflow-y: hidden;
  padding: 4px 0;
  /* Chromium 123+ 原生自适应；JS（autoResizeComposer）为旧 WebView 兜底 */
  field-sizing: content;
}
.mh__send {
  appearance: none;
  cursor: pointer;
  width: 34px;
  height: 34px;
  border-radius: 50%;
  border: 0;
  background: var(--aicss-accent);
  color: var(--color-white);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 auto;
  transition: transform 0.16s var(--m-ease-spring), opacity 0.16s ease;
}
.mh__send:active {
  transform: scale(0.92);
}
.mh__send:disabled {
  opacity: 0.35;
  cursor: default;
  transform: none;
}
.mh__hint {
  margin: 18px 0 0;
  font-size: 11px;
  color: var(--aicss-subtle);
  line-height: 1.6;
}
.mh__clarify {
  margin-top: 18px;
  width: 100%;
  max-width: 340px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  text-align: left;
}
.mh__clarify-title {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-text-2);
}
.mh__cand {
  appearance: none;
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 11px 12px;
  border-radius: 14px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  box-shadow: var(--aicss-shadow-card);
  text-align: left;
}
.mh__cand-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.mh__cand-title {
  font-size: 13px;
  font-weight: 650;
  color: var(--aicss-text);
}
.mh__cand-sub {
  font-size: 11px;
  color: var(--aicss-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mh__chev {
  color: var(--aicss-subtle);
  flex: 0 0 auto;
}
.mh__none {
  appearance: none;
  cursor: pointer;
  align-self: flex-start;
  border: 0;
  background: transparent;
  padding: 2px 0;
  font-size: 11.5px;
  color: var(--aicss-accent-text);
  text-decoration: underline;
}
</style>
