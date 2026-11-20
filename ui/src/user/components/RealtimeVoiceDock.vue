<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import io, { Socket } from 'socket.io-client'
import { socketConnectionUrl, socketPath } from '@/shared/config'
import { useCredentialStore } from '@/shared/stores/credential'
import { getCredentialAccessToken } from '@/shared/utils/auth'

type DockState =
  | 'idle'
  | 'connecting'
  | 'listening'
  | 'transcribing'
  | 'thinking'
  | 'speaking'
  | 'paused'
  | 'error'

type VoiceServerEvent =
  | { event: 'rt.state'; data: Record<string, unknown> }
  | { event: 'rt.transcript'; data: Record<string, unknown> }
  | { event: 'rt.agent'; data: Record<string, unknown> }
  | { event: 'rt.stream'; data: Record<string, unknown> }
  | { event: 'rt.audio'; data: Record<string, unknown> }
  | { event: 'rt.pcm'; data: Record<string, unknown> }
  | { event: 'rt.barge-in'; data: Record<string, unknown> }
  | { event: 'rt.control'; data: Record<string, unknown> }
  | { event: 'rt.error'; data: Record<string, unknown> }
  | { event: 'rt.turn-complete'; data: Record<string, unknown> }

const props = withDefaults(
  defineProps<{
    active?: boolean
  }>(),
  {
    active: false,
  },
)

const emit = defineEmits<{
  (e: 'update:active', value: boolean): void
  (e: 'error', error: unknown): void
  (e: 'turn-start', text: string): void
  (e: 'stream-event', payload: { event: string; data: Record<string, unknown> }): void
  (e: 'turn-complete'): void
}>()

const { t } = useI18n()
const credentialStore = useCredentialStore()
const accessToken = computed(() => getCredentialAccessToken(credentialStore.credential))

const enabled = ref(props.active)
const state = ref<DockState>('idle')
const level = ref(0)
// 对话式展示：用户最近一句识别结果 + 助手正在流出的正文（不重复消息列表的完整渲染）
const lastUserText = ref('')
const assistantDraft = ref('')

let socket: Socket | null = null
let stream: MediaStream | null = null
let audioContext: AudioContext | null = null
let processor: ScriptProcessorNode | null = null
let audioElement: HTMLAudioElement | null = null
let speechActive = false
// 用户主动暂停/停止后，忽略服务端的 listening 覆盖（否则暂停按钮看起来没生效）
let pausedByUser = false
let lastVoiceAt = 0
let destroyed = false
let playbackQueue: { blob: Blob; sentence: string }[] = []
let playing = false
// 端到端实时语音（豆包 S2S）直出的 PCM16 流：按到达顺序用 AudioContext 无缝排队播放
let pcmChunks: { samples: Float32Array; rate: number }[] = []
let pcmSources: AudioBufferSourceNode[] = []
let pcmNextAt = 0
let pcmPumping = false

const statusKey = computed(() => {
  const key = `home.messages.voiceDock${state.value[0].toUpperCase()}${state.value.slice(1)}`
  return key
})

const barStyle = (index: number) => {
  return {
    height: `${Math.max(8, 18 + level.value * 46 + (index === 2 ? 4 : 0))}%`,
    animationDelay: `${index * 0.12}s`,
  }
}

const resetAudioPipeline = () => {
  stopPlayback()
}

const stopPlayback = () => {
  if (audioElement) {
    audioElement.pause()
    audioElement.removeAttribute('src')
    audioElement = null
  }
  playbackQueue = []
  playing = false
  stopPcmPlayback()
}

const stopPcmPlayback = () => {
  pcmChunks = []
  pcmSources.forEach((source) => {
    try {
      source.stop()
    } catch {
      // source 可能已经结束，忽略
    }
  })
  pcmSources = []
  pcmNextAt = 0
  pcmPumping = false
}

const isAudioPlaying = () => playing || pcmSources.length > 0 || pcmChunks.length > 0

const base64ToBytes = (value: string): Uint8Array => {
  const binary = atob(value)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }
  return bytes
}

const enqueuePcm = (audioBase64: string, sampleRate: number) => {
  if (!audioBase64 || destroyed) return
  try {
    const bytes = base64ToBytes(audioBase64)
    if (bytes.length < 2) return
    const sampleCount = Math.floor(bytes.length / 2)
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
    const samples = new Float32Array(sampleCount)
    for (let i = 0; i < sampleCount; i += 1) {
      samples[i] = view.getInt16(i * 2, true) / 32768
    }
    pcmChunks.push({ samples, rate: sampleRate > 0 ? sampleRate : 24000 })
    void pumpPcm()
  } catch {
    // 忽略损坏的音频块
  }
}

const pumpPcm = async () => {
  if (pcmPumping || destroyed) return
  const AudioContextClass =
    window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
  if (!audioContext) audioContext = new AudioContextClass()
  if (audioContext.state === 'suspended') {
    try {
      await audioContext.resume()
    } catch {
      return
    }
  }
  pcmPumping = true
  const playNext = () => {
    if (destroyed || !audioContext) {
      pcmPumping = false
      return
    }
    const item = pcmChunks.shift()
    if (!item) {
      pcmPumping = false
      pcmNextAt = 0
      return
    }
    const buffer = audioContext.createBuffer(1, item.samples.length, item.rate)
    buffer.copyToChannel(item.samples as unknown as Float32Array<ArrayBuffer>, 0)
    const source = audioContext.createBufferSource()
    source.buffer = buffer
    source.connect(audioContext.destination)
    const now = audioContext.currentTime
    const startAt = Math.max(now, pcmNextAt || now)
    source.start(startAt)
    pcmNextAt = startAt + buffer.duration
    pcmSources.push(source)
    source.onended = () => {
      pcmSources = pcmSources.filter((entry) => entry !== source)
      playNext()
    }
  }
  playNext()
}

const playSentence = (audioBase64: string, sentence: string) => {
  if (!audioBase64 || destroyed) return
  try {
    const binary = atob(audioBase64)
    const bytes = new Uint8Array(binary.length)
    for (let i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i)
    }
    const blob = new Blob([bytes as unknown as BlobPart], { type: 'audio/mpeg' })
    playbackQueue.push({ blob, sentence })
    void pumpPlayback()
  } catch {
    // ignore malformed audio frame
  }
}

const pumpPlayback = async () => {
  if (playing || destroyed) return
  const item = playbackQueue.shift()
  if (!item) return
  playing = true
  const audio = new Audio()
  audioElement = audio
  audio.src = URL.createObjectURL(item.blob)
  audio.onended = () => {
    URL.revokeObjectURL(audio.src)
    playing = false
    void pumpPlayback()
  }
  audio.onerror = () => {
    URL.revokeObjectURL(audio.src)
    playing = false
    void pumpPlayback()
  }
  try {
    await audio.play()
  } catch {
    playing = false
    void pumpPlayback()
  }
}

const setState = (value: DockState) => {
  state.value = value
}

const emitBarge = () => {
  if (!socket?.connected || !enabled.value) return
  stopPlayback()
  socket.emit('rt.barge')
}

const handleServerEvent = (payload: VoiceServerEvent) => {
  const event = payload.event
  const data = payload.data || {}
  if (event === 'rt.state') {
    const serverState = String(data.state || '')
    if (serverState === 'listening') {
      if (!pausedByUser) setState('listening')
    }
    else if (serverState === 'transcribing') setState('transcribing')
    else if (serverState === 'thinking') setState('thinking')
    else if (serverState === 'speaking') setState('speaking')
    else if (serverState === 'paused') setState('paused')
  } else if (event === 'rt.transcript') {
    if (data.final) {
      const text = String(data.text || '').trim()
      if (text) {
        lastUserText.value = text
        assistantDraft.value = ''
      }
      setState('thinking')
      emit('turn-start', String(data.text || ''))
    }
  } else if (event === 'rt.agent') {
    // S2S 助手文本（闲聊与 Agent handoff 都走这条）：坞内展示最近一段
    const delta = String(data.delta || '')
    if (delta) assistantDraft.value = (assistantDraft.value + delta).slice(-600)
    setState('speaking')
  } else if (event === 'rt.stream') {
    const innerEvent = String((data as { event?: string }).event || '')
    const innerData = ((data as { data?: Record<string, unknown> }).data || {}) as Record<string, unknown>
    if (innerEvent === 'agent_message') {
      const chunk = String(innerData.answer ?? '')
      if (chunk) assistantDraft.value = (assistantDraft.value + chunk).slice(-600)
    }
    emit('stream-event', { event: innerEvent, data: innerData })
  } else if (event === 'rt.audio') {
    setState('speaking')
    playSentence(String(data.audio || ''), String(data.sentence || ''))
  } else if (event === 'rt.pcm') {
    setState('speaking')
    enqueuePcm(String(data.audio || ''), Number(data.sample_rate || 24000))
  } else if (event === 'rt.barge-in') {
    // 全双工链路里模型检测到用户开口：立即停止本地播报，避免抢话
    stopPlayback()
    setState('listening')
  } else if (event === 'rt.control') {
    stopPlayback()
    setState('listening')
  } else if (event === 'rt.error') {
    setState('error')
    emit('error', new Error(String(data.message || 'voice session error')))
  } else if (event === 'rt.turn-complete') {
    emit('turn-complete')
  }
}

const connectSocket = () => {
  if (socket || destroyed || !enabled.value) return
  setState('connecting')
  socket = io(`${socketConnectionUrl}/rt-voice`, {
    auth: (callback) => {
      callback({ token: accessToken.value })
    },
    path: socketPath,
    transports: ['websocket'],
    reconnection: true,
    reconnectionDelay: 1000,
    reconnectionDelayMax: 5000,
    reconnectionAttempts: 5,
  })
  socket.on('connect', () => {
    if (!socket) return
    socket.emit('rt.start', { sample_rate: audioContext?.sampleRate || 16000 })
  })
  socket.on('rt.state', (data) => handleServerEvent({ event: 'rt.state', data }))
  socket.on('rt.transcript', (data) => handleServerEvent({ event: 'rt.transcript', data }))
  socket.on('rt.agent', (data) => handleServerEvent({ event: 'rt.agent', data }))
  socket.on('rt.stream', (data) => handleServerEvent({ event: 'rt.stream', data }))
  socket.on('rt.audio', (data) => handleServerEvent({ event: 'rt.audio', data }))
  socket.on('rt.pcm', (data) => handleServerEvent({ event: 'rt.pcm', data }))
  socket.on('rt.barge-in', (data) => handleServerEvent({ event: 'rt.barge-in', data }))
  socket.on('rt.control', (data) => handleServerEvent({ event: 'rt.control', data }))
  socket.on('rt.error', (data) => handleServerEvent({ event: 'rt.error', data }))
  socket.on('disconnect', () => {
    if (enabled.value && !destroyed) setState('error')
  })
  socket.on('connect_error', (error) => {
    setState('error')
    emit('error', error)
  })
}

const disconnectSocket = () => {
  if (!socket) return
  socket.off()
  socket.disconnect()
  socket = null
}

const startCapture = async () => {
  if (destroyed || !enabled.value) return
  const AudioContextClass = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
  if (!audioContext) audioContext = new AudioContextClass()
  if (audioContext.state === 'suspended') {
    try {
      await audioContext.resume()
    } catch {
      // 浏览器仍可能要求再次用户手势，稍后通过点击触发恢复
    }
  }
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true })
  } catch (error) {
    setState('error')
    emit('error', error)
    return
  }
  if (audioContext.state === 'suspended') {
    try {
      await audioContext.resume()
    } catch {
      // 麦克风授权后仍未恢复时保持采集，等待页面手势
    }
  }

  const source = audioContext.createMediaStreamSource(stream)

  processor = audioContext.createScriptProcessor(2048, 1, 1)
  source.connect(processor)
  const muteSink = audioContext.createGain()
  muteSink.gain.value = 0
  processor.connect(muteSink)
  muteSink.connect(audioContext.destination)
  processor.onaudioprocess = (event) => {
    if (!enabled.value || destroyed) return
    const input = event.inputBuffer.getChannelData(0)
    const pcm = new Int16Array(input.length)
    let sumSquares = 0
    for (let i = 0; i < input.length; i += 1) {
      const sample = Math.max(-1, Math.min(1, input[i]))
      pcm[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff
      sumSquares += sample * sample
    }
    const rms = Math.sqrt(sumSquares / input.length) * 32768
    level.value = Math.max(0, Math.min(1, rms / 16000))

    const now = Date.now()
    if (rms >= 900) {
      if (isAudioPlaying()) emitBarge()
      speechActive = true
      lastVoiceAt = now
    } else if (speechActive && now - lastVoiceAt > 4000) {
      speechActive = false
    }

    if (socket?.connected) {
      const buffer = pcm.buffer.slice(0)
      socket.emit('rt.audio', buffer)
    }
  }
  setState('listening')
}

const stopCapture = () => {
  if (processor) {
    processor.disconnect()
    processor.onaudioprocess = null
    processor = null
  }
  if (audioContext && audioContext.state !== 'closed') {
    void audioContext.close()
  }
  audioContext = null
  if (stream) {
    stream.getTracks().forEach((track) => track.stop())
    stream = null
  }
  resetAudioPipeline()
}

const start = async () => {
  const AudioContextClass = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
  if (!audioContext) audioContext = new AudioContextClass()
  if (audioContext.state === 'suspended') {
    try {
      await audioContext.resume()
    } catch {
      // 忽略；startCapture 里会再次尝试
    }
  }
  connectSocket()
  await startCapture()
}

const cancel = () => {
  pausedByUser = false
  stopCapture()
  if (socket?.connected) socket.emit('rt.stop')
  disconnectSocket()
  speechActive = false
  setState('idle')
}

const handleStop = () => {
  stopPlayback()
  pausedByUser = true
  if (socket?.connected) socket.emit('rt.stop')
  speechActive = false
  setState('paused')
}

const handleResume = () => {
  pausedByUser = false
  if (socket?.connected) socket.emit('rt.resume')
  setState('listening')
}

const handlePauseResume = () => {
  if (state.value === 'paused') {
    handleResume()
  } else {
    handleStop()
  }
}

const toggle = async () => {
  const next = !enabled.value
  enabled.value = next
  emit('update:active', next)
  if (next) {
    await start()
  } else {
    await cancel()
  }
}

watch(
  () => props.active,
  (value) => {
    if (value === enabled.value) return
    enabled.value = value
    if (value) {
      void start()
    } else {
      void cancel()
    }
  },
)

onMounted(() => {
  // 从「互动式对话」菜单进入时组件就是 active：挂载即开始采集，
  // 不再需要用户再点一次开关（浏览器手势上下文仍在点击后的调用链里）。
  if (enabled.value) void start()
})

onUnmounted(() => {
  destroyed = true
  void cancel()
})

defineExpose({
  start,
  cancel,
  stopListening: () => {
    stopPlayback()
  },
  resumeListening: () => {
    setState('listening')
  },
})
</script>

<template>
  <div v-if="enabled" class="voice-panel" :class="{ 'voice-panel--error': state === 'error' }">
    <div class="voice-panel__head">
      <span class="voice-panel__dot" :class="`voice-panel__dot--${state}`" />
      <span class="voice-panel__status">{{ t(statusKey) }}</span>
      <span class="voice-panel__spacer" />
      <button
        type="button"
        class="voice-panel__action"
        @click="handlePauseResume"
      >
        {{ state === 'paused' ? t('home.messages.voiceDockResume') : t('home.messages.voiceDockPause') }}
      </button>
      <button
        type="button"
        class="voice-panel__close"
        :title="t('home.messages.voiceDockBackToKeyboard')"
        :aria-label="t('home.messages.voiceDockBackToKeyboard')"
        @click="toggle"
      >
        <svg fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" d="M6 6l12 12M18 6L6 18" />
        </svg>
      </button>
    </div>

    <div class="voice-panel__body">
      <p v-if="lastUserText" class="voice-panel__user">{{ lastUserText }}</p>
      <p v-if="assistantDraft" class="voice-panel__assistant">{{ assistantDraft }}</p>
      <p v-else-if="!lastUserText" class="voice-panel__hint">
        {{ t('home.messages.voiceDockHint') }}
      </p>
    </div>

    <div class="voice-panel__visual" :class="{ 'is-active': state === 'listening' }">
      <span
        v-for="index in 5"
        :key="index"
        class="voice-panel__bar"
        :class="{ 'is-listening': state === 'listening' }"
        :style="barStyle(index)"
      />
    </div>
  </div>
</template>

<style scoped>
.voice-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  width: 100%;
  min-height: 138px;
  padding: 14px 16px;
  border: 1px solid color-mix(in srgb, var(--aicss-accent) 42%, var(--aicss-border));
  border-radius: var(--aicss-radius, 16px);
  background: var(--aicss-surface);
  box-shadow: var(--aicss-shadow-card);
}

.voice-panel--error {
  border-color: color-mix(in srgb, var(--aicss-danger) 46%, var(--aicss-border));
}

.voice-panel__head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.voice-panel__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: 0 0 auto;
  background: var(--aicss-muted);
}

.voice-panel__dot--listening,
.voice-panel__dot--transcribing,
.voice-panel__dot--thinking,
.voice-panel__dot--speaking {
  background: var(--aicss-accent);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--aicss-accent) 18%, transparent);
}

.voice-panel__dot--listening,
.voice-panel__dot--speaking {
  animation: voice-panel-pulse 1.2s ease-in-out infinite;
}

.voice-panel__dot--error {
  background: var(--aicss-danger);
}

.voice-panel__status {
  font-size: 12.5px;
  color: var(--aicss-muted);
  white-space: nowrap;
}

.voice-panel__spacer {
  flex: 1 1 auto;
}

.voice-panel__action,
.voice-panel__close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface-2);
  color: var(--aicss-text-2);
  transition: background 0.2s ease, border-color 0.2s ease, color 0.2s ease;
}

.voice-panel__action {
  height: 28px;
  padding: 0 12px;
  border-radius: 999px;
  font-size: 12px;
}

.voice-panel__close {
  width: 28px;
  height: 28px;
  border-radius: 8px;
}

.voice-panel__close svg {
  width: 15px;
  height: 15px;
}

.voice-panel__action:hover,
.voice-panel__close:hover {
  background: color-mix(in srgb, var(--aicss-accent) 10%, var(--aicss-surface-2));
  border-color: color-mix(in srgb, var(--aicss-accent) 40%, var(--aicss-border));
  color: var(--aicss-accent);
}

.voice-panel__body {
  flex: 1 1 auto;
  min-height: 44px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  justify-content: flex-end;
  overflow: hidden;
}

.voice-panel__user {
  align-self: flex-end;
  max-width: 86%;
  margin: 0;
  padding: 7px 12px;
  border-radius: 14px;
  background: var(--aicss-surface-2);
  color: var(--aicss-text);
  font-size: 14px;
  line-height: 1.5;
  word-break: break-word;
}

.voice-panel__assistant {
  display: -webkit-box;
  margin: 0;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
  color: var(--aicss-text-2);
  font-size: 13.5px;
  line-height: 1.6;
  word-break: break-word;
}

.voice-panel__hint {
  margin: 0;
  color: var(--aicss-subtle);
  font-size: 13px;
}

.voice-panel__visual {
  display: flex;
  align-items: flex-end;
  gap: 3px;
  height: 14px;
}

.voice-panel__bar {
  width: 3px;
  border-radius: 2px;
  background: color-mix(in srgb, var(--aicss-accent) 55%, var(--aicss-border));
  transition: height 0.2s ease;
}

.voice-panel__visual.is-active .voice-panel__bar {
  background: var(--aicss-accent);
}

@keyframes voice-panel-pulse {
  0%,
  100% {
    opacity: 1;
    transform: scale(1);
  }
  50% {
    opacity: 0.55;
    transform: scale(0.82);
  }
}

@media (prefers-reduced-motion: reduce) {
  .voice-panel__dot--listening,
  .voice-panel__dot--speaking {
    animation: none;
  }
}
</style>
