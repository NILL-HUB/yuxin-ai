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
        <div class="mh__wave">
          <i v-for="bar in 9" :key="bar" :style="{ height: `${10 + ((bar * 7) % 34)}px` }" />
        </div>
        <p v-if="voiceMode === 'locked'" class="mh__lock-hint">
          {{ t('mobile.home.lockHint') }}
        </p>
        <p v-else>{{ t('mobile.home.listening') }}</p>
        <div
          v-if="voiceMode === 'recording'"
          class="mh__track"
          :class="{
            'is-live': gesture === 'live',
            'is-lock': gesture === 'lock',
            'is-cancel': gesture === 'cancel',
          }"
        >
          <div class="mh__track-head">
            <span class="mh__track-side is-left">{{ t('mobile.home.trackLive') }}</span>
            <span class="mh__track-side is-right">{{ t('mobile.home.trackLock') }}</span>
          </div>
          <div class="mh__track-rail">
            <i
              class="mh__track-thumb"
              :style="{ transform: `translateX(${thumbX}px)` }"
            />
          </div>
          <p class="mh__track-hint">
            <template v-if="gesture === 'cancel'">{{ t('mobile.home.releaseToCancel') }}</template>
            <template v-else-if="gesture === 'lock'">{{ t('mobile.home.releaseToLock') }}</template>
            <template v-else-if="gesture === 'live'">{{ t('mobile.home.releaseToLive') }}</template>
            <template v-else>{{ t('mobile.home.slideHint') }}</template>
          </p>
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

      <form
        v-if="typing && voiceMode === 'idle'"
        class="mh__composer"
        @submit.prevent="submitText"
      >
        <input
          v-model="draft"
          :placeholder="t('mobile.home.placeholder')"
          :disabled="routing"
          enterkeyhint="send"
        />
        <button
          type="submit"
          class="mh__send"
          :disabled="!draft.trim() || routing"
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
import { Message } from '@arco-design/web-vue'
import AudioRecorder from 'js-audio-recorder'

import { useAccountStore } from '@/shared/stores/account'
import { homeRoute } from '@/shared/services/assistant-agent'
import { getConversationPlacements } from '@/shared/services/conversation'
import { useAudioToText } from '@/shared/hooks/use-audio'

import RealtimeVoiceDock from '@/user/components/RealtimeVoiceDock.vue'
import { resolveVoiceGesture } from './voice-gesture'
import { useMobileApprovalsLive } from './use-mobile-approvals-live'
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
const { badgeCount, start: startApprovalsLive, stop: stopApprovalsLive } =
  useMobileApprovalsLive()

type VoiceMode = 'idle' | 'recording' | 'locked' | 'live'

const draft = ref('')
const typing = ref(false)
const routing = ref(false)
const voiceMode = ref<VoiceMode>('idle')
const gesture = ref<'none' | 'lock' | 'live' | 'cancel'>('none')
const dragX = ref(0)
const dragY = ref(0)
/** 轨道滑块位置（clamp 到轨道内，避免拇指跑出轨道）。 */
const thumbX = computed(() => Math.max(-100, Math.min(100, dragX.value)))
const resetDrag = () => {
  dragX.value = 0
  dragY.value = 0
  gesture.value = 'none'
}
const candidates = ref<HomeRouteCandidate[]>([])
const pickerVisible = ref(false)
const pendingText = ref('')
const conversationCount = ref(0)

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

const focusTyping = async () => {
  typing.value = true
  await nextTick()
  const input = document.querySelector<HTMLInputElement>('.mh__composer input')
  input?.focus()
}

const submitText = () => {
  const text = draft.value.trim()
  if (!text || routing.value) return
  draft.value = ''
  typing.value = false
  void routeAndSend(text)
}

const routeAndSend = async (text: string) => {
  routing.value = true
  try {
    const response = await homeRoute(text)
    const data = response.data
    if (data.decision === 'resume' && data.conversation_id) {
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
    Message.error(t('mobile.home.routeFailed'))
  } finally {
    routing.value = false
  }
}

const pickCandidate = (item: HomeRouteCandidate) => {
  const text = pendingText.value
  candidates.value = []
  pendingText.value = ''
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
  void router.push({ path: '/m/session/new', query })
}

const attachPressListeners = () => {
  window.addEventListener('pointermove', onPressMove, { passive: true })
  window.addEventListener('pointerup', onPressEnd)
  window.addEventListener('pointercancel', onPressCancel)
}

const detachPressListeners = () => {
  window.removeEventListener('pointermove', onPressMove)
  window.removeEventListener('pointerup', onPressEnd)
  window.removeEventListener('pointercancel', onPressCancel)
}

const onPressStart = async (event: PointerEvent) => {
  if (routing.value || voiceMode.value !== 'idle') return
  pressStartX = event.clientX
  pressStartY = event.clientY
  gesture.value = 'none'
  recorder = new AudioRecorder() as unknown as RecorderLike
  try {
    voiceMode.value = 'recording'
    attachPressListeners()
    await recorder.start()
  } catch {
    detachPressListeners()
    voiceMode.value = 'idle'
    recorder = null
    Message.error(t('mobile.home.recordFailed'))
  }
}

/** 按住后左滑=实时对话；右滑=锁定持续收听；上滑=取消（判定见 voice-gesture.ts）。 */
/**
 * 拖动过程只做可视化（轨道 + 方向高亮），**不在拖动中切换模式**：
 * 2026-11-17 反馈“容易误触”——松手时才按最终位移执行，避免滑到一半就被锁定/进实时。
 */
const onPressMove = (event: PointerEvent) => {
  if (voiceMode.value !== 'recording') return
  const dx = event.clientX - pressStartX
  const dy = event.clientY - pressStartY
  dragX.value = Math.max(-120, Math.min(120, dx))
  dragY.value = dy
  gesture.value = resolveVoiceGesture(dx, dy)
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

const onPressEnd = async () => {
  detachPressListeners()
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

const onPressCancel = async () => {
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
  padding: calc(10px + env(safe-area-inset-top, 0px)) 14px 4px;
}
.mh__brand {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}
.mh__mark {
  width: 24px;
  height: 24px;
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
  font-size: 13px;
  font-weight: 700;
  color: var(--aicss-text);
}
.mh__actions {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 6px;
}
.mh__pill {
  appearance: none;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 10px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  color: var(--aicss-text-2);
  font-size: 11.5px;
  font-weight: 600;
}
.mh__count {
  color: var(--aicss-subtle);
  font-weight: 600;
}
.mh__bell {
  appearance: none;
  cursor: pointer;
  position: relative;
  width: 30px;
  height: 30px;
  border-radius: 10px;
  border: 0;
  background: transparent;
  color: var(--aicss-muted);
  display: inline-flex;
  align-items: center;
  justify-content: center;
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
  width: 30px;
  height: 30px;
  border-radius: 50%;
  border: 0;
  background: var(--aicss-accent);
  color: var(--color-white);
  font-size: 11.5px;
  font-weight: 700;
}
.mh__body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 0 24px 42px;
  text-align: center;
}
.mh__hello {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--aicss-muted);
}
.mh__title {
  margin: 0 0 24px;
  font-size: 25px;
  font-weight: 700;
  letter-spacing: -0.4px;
  color: var(--aicss-text);
}
.mh__title span {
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
  margin-top: 72px;
  width: 92px;
  height: 92px;
  border-radius: 50%;
  border: 0;
  background: var(--aicss-accent);
  color: var(--color-white);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  box-shadow:
    0 0 0 12px color-mix(in srgb, var(--aicss-accent) 10%, transparent),
    0 0 0 26px color-mix(in srgb, var(--aicss-accent) 5%, transparent),
    0 16px 38px color-mix(in srgb, var(--aicss-accent) 34%, transparent);
}
.mh__mic:disabled {
  opacity: 0.6;
  animation: none;
}

/* 语音按钮呼吸（待机提示可按住；录音/禁用/减少动效时停止） */
@keyframes mh-breathe {
  0%,
  100% {
    transform: scale(1);
  }
  50% {
    transform: scale(1.045);
  }
}
.mh__mic {
  animation: mh-breathe 3.6s ease-in-out infinite;
  will-change: transform;
}
@media (prefers-reduced-motion: reduce) {
  .mh__mic {
    animation: none;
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
  gap: 10px;
  margin-top: 72px;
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
/* 滑动轨道（录音态）：左=实时、右=锁定、上滑=取消；松手才生效 */
.mh__track {
  width: 300px;
  max-width: 86vw;
  margin-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  transition: transform 0.16s ease;
}
.mh__track.is-cancel {
  transform: translateY(-10px);
}
.mh__track-head {
  display: flex;
  justify-content: space-between;
  font-size: 10.5px;
  color: var(--aicss-subtle);
}
.mh__track-side {
  transition: color 0.15s ease;
}
.mh__track.is-live .is-left,
.mh__track.is-lock .is-right {
  color: var(--aicss-accent-text);
  font-weight: 700;
}
.mh__track-rail {
  position: relative;
  height: 6px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  transition: background 0.18s ease;
}
.mh__track-rail::before {
  content: "";
  position: absolute;
  left: 50%;
  top: -4px;
  bottom: -4px;
  width: 2px;
  border-radius: 2px;
  background: var(--aicss-border);
  transform: translateX(-50%);
}
.mh__track.is-live .mh__track-rail {
  background: linear-gradient(
    90deg,
    color-mix(in srgb, var(--aicss-accent) 24%, var(--aicss-surface-2)),
    var(--aicss-surface-2)
  );
}
.mh__track.is-lock .mh__track-rail {
  background: linear-gradient(
    270deg,
    color-mix(in srgb, var(--aicss-accent) 24%, var(--aicss-surface-2)),
    var(--aicss-surface-2)
  );
}
.mh__track.is-cancel .mh__track-rail {
  background: var(--aicss-danger-soft);
}
.mh__track-thumb {
  position: absolute;
  left: 50%;
  top: 50%;
  width: 20px;
  height: 20px;
  margin: -10px 0 0 -10px;
  border-radius: 50%;
  display: block;
  background: var(--aicss-accent);
  box-shadow: 0 2px 8px color-mix(in srgb, var(--aicss-accent) 42%, transparent);
  transition: transform 0.08s linear, background 0.15s ease;
}
.mh__track.is-cancel .mh__track-thumb {
  background: var(--aicss-danger);
  box-shadow: 0 2px 10px color-mix(in srgb, var(--aicss-danger) 42%, transparent);
}
.mh__track-hint {
  margin: 0;
  min-height: 14px;
  text-align: center;
  font-size: 10.5px;
  color: var(--aicss-subtle);
  transition: color 0.15s ease;
}
.mh__track.is-live .mh__track-hint,
.mh__track.is-lock .mh__track-hint {
  color: var(--aicss-accent-text);
  font-weight: 600;
}
.mh__track.is-cancel .mh__track-hint {
  color: var(--aicss-danger);
  font-weight: 600;
}


.mh__lock-hint {
  color: var(--aicss-accent-text) !important;
  font-weight: 600;
}

.mh__gesture {
  display: flex;
  gap: 10px;
  margin-top: 4px;
  font-size: 10.5px;
  color: var(--aicss-subtle);
}
.mh__gesture span {
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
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
}
.mh__kb {
  appearance: none;
  cursor: pointer;
  margin-top: 14px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 13px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  color: var(--aicss-subtle);
  font-size: 11.5px;
}
.mh__composer {
  margin-top: 14px;
  width: 100%;
  max-width: 320px;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 6px 6px 14px;
  background: var(--aicss-surface);
  border: 1px solid var(--aicss-border);
  border-radius: 999px;
  box-shadow: var(--aicss-shadow-card);
}
.mh__composer input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: none;
  background: transparent;
  font-size: 13px;
  color: var(--aicss-text);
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
}
.mh__send:disabled {
  opacity: 0.5;
  cursor: default;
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
