<script setup lang="ts">
/**
 * 桌面客户端设置（生产标准入口，2026-12-10）。
 *
 * 此前这些内容以「本地设备」调试卡片的形式内嵌在首页输入框上方：
 * worker 进程 pid、唤醒词开关、开机自启、检查更新、平台扫码登录按钮全挤在一起，
 * 且平台登录只能从这里点。现在按用途拆进设置页：
 *
 * - 通用：开机自启、检查更新（用户会主动改的客户端行为）
 * - 语音唤醒：开关 + 唤醒词（默认「小钰小钰」）+ 就绪状态（缺依赖/模型时给出原因）
 * - 平台账号：只读状态 + 退出登录；**登录入口只在对话里按需弹出**（说一句
 *   「帮我把这篇发到小红书」，小钰需要时会让用户扫码）
 * - 诊断：worker 进程与 pid（折叠，排障用，不再默认暴露在首页）
 *
 * 只在桌面客户端渲染（`window.yujianwoDesktop` 不存在时整块不出现）。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'

import { createAudioRecorder, type AudioRecorderLike } from '@/shared/utils/audio-recorder'
import { getErrorMessage } from '@/shared/utils/error'
import {
  deleteVoiceprint,
  getVoiceprintStatus,
  getVoiceprintVector,
  saveVoiceprint,
  type VoiceprintStatus,
} from '@/shared/services/voiceprint'

const { t } = useI18n()

type WorkerInfo = { running: boolean; pid?: number; version?: string | null }
type UpdateStatus = 'checking' | 'available' | 'not-available' | 'downloaded' | 'error' | 'disabled'
type UpdatePayload = {
  status: UpdateStatus
  version?: string | null
  releaseNotes?: string
  manual?: boolean
}
type WakeStatus = {
  running: boolean
  enabled: boolean
  keyword: string
  engine: string
  voskModel: string
}
type WakeProbe = {
  ready: boolean
  reason?: string
  engine?: string
  keyword?: string
  voiceprint_ready?: boolean
  voiceprint_reason?: string
}
type VoiceprintLocalStatus = { ok: boolean; voiceprint_cached?: boolean; error?: string }
type VoiceprintEnrollResult = {
  ok: boolean
  embedding?: string
  dimension?: number
  model_name?: string
  error?: string
}
type PlatformSession = {
  platform: string
  name: string
  enabled: boolean
  logged_in: boolean
  status: string
}
type DesktopApi = {
  workersStatus: () => Promise<Record<string, WorkerInfo>>
  getWorkerVersions: () => Promise<Record<string, WorkerInfo>>
  getLaunchAtLogin: () => Promise<boolean>
  setLaunchAtLogin: (enabled: boolean) => Promise<unknown>
  checkForUpdates: () => Promise<{ ok: boolean; reason?: string }>
  onUpdateStatus: (callback: (payload: UpdatePayload) => void) => () => void
  wakeStatus: () => Promise<WakeStatus>
  wakeEnable: (keyword?: string) => Promise<WakeStatus>
  wakeDisable: () => Promise<WakeStatus>
  wakeConfigure: (keyword: string) => Promise<WakeStatus>
  wakeProbe: () => Promise<WakeProbe>
  voiceprintStatus: () => Promise<VoiceprintLocalStatus>
  voiceprintEnroll: (wav: Uint8Array) => Promise<VoiceprintEnrollResult>
  voiceprintCache: (embedding: string) => Promise<VoiceprintLocalStatus>
  voiceprintClearLocal: () => Promise<VoiceprintLocalStatus>
  voiceprintVerify: (wav: Uint8Array) => Promise<{ ok: boolean; score?: number; pass?: boolean; error?: string }>
  computerForeground?: {
    get: () => Promise<{ mode: 'auto' | 'off'; active: boolean }>
    set: (mode: 'auto' | 'off') => Promise<{ mode: 'auto' | 'off'; active: boolean }>
    stop: () => Promise<{ mode: 'auto' | 'off'; active: boolean }>
    onStateChange: (callback: (payload: { mode: 'auto' | 'off'; active: boolean }) => void) => () => void
  }
  platformLogout: (platform: string) => Promise<{ ok: boolean; platform?: string; reason?: string }>
  platformSessions: () => Promise<{
    platforms?: Array<{ key: string; name: string }>
    sessions?: PlatformSession[]
  }>
}

const desktopApi = (window as unknown as { yujianwoDesktop?: DesktopApi }).yujianwoDesktop

const workers = ref<Record<string, WorkerInfo>>({})
const launchAtLogin = ref(false)
const updating = ref(false)
const updateNote = ref('')
let disposeUpdateStatus: (() => void) | null = null

const wakeEnabled = ref(false)
const wakeRunning = ref(false)
const wakeKeyword = ref('小钰小钰')
const wakeKeywordDraft = ref('小钰小钰')
const wakeEngine = ref('sherpa_kws')
const wakeProbeState = ref<WakeProbe | null>(null)
const wakeBusy = ref(false)
// 支持的唤醒词候选：必须与随包 kws/keywords.txt 一致（候选外无法命中，
// 所以不提供自由输入，避免「改了词但永远唤不醒」）
const WAKE_KEYWORD_OPTIONS = ['小钰小钰', '你好小钰', '小钰', '钰钰'] as const

// 电脑接管（2026-12-10）：不再是常驻开关。
// 默认方案是 cua 后台控制；只有它做不到时 Agent 才**自动降级**到前台 GUI，
// 此时屏幕顶部才出现状态条与光标轨迹，操作结束自动消失。
// 这个开关只决定「允不允许自动降级」。
const foregroundAllowed = ref(true)
const guiActiveNow = ref(false)
const foregroundBusy = ref(false)
let disposeForegroundState: (() => void) | null = null

/** 无 native 桥（Web/浏览器）时整块不渲染：前台降级是桌面端专属能力 */
const foregroundAvailable = computed(() => Boolean(desktopApi?.computerForeground))

const applyForegroundState = (payload: { mode?: string; active?: boolean }) => {
  foregroundAllowed.value = String(payload?.mode || 'auto') !== 'off'
  guiActiveNow.value = Boolean(payload?.active)
}

const refreshForeground = async () => {
  if (!desktopApi?.computerForeground) return
  try {
    applyForegroundState(await desktopApi.computerForeground.get())
  } catch {
    /* 桌面端版本较旧（无此能力）时静默 */
  }
}

const toggleForegroundAllowed = async (next: boolean) => {
  if (!desktopApi?.computerForeground) return
  foregroundBusy.value = true
  try {
    applyForegroundState(await desktopApi.computerForeground.set(next ? 'auto' : 'off'))
  } catch {
    Message.error(t('desktopDevice.foregroundToggleFailed'))
  } finally {
    foregroundBusy.value = false
  }
}

const stopGuiNow = async () => {
  if (!desktopApi?.computerForeground) return
  try {
    applyForegroundState(await desktopApi.computerForeground.stop())
  } catch {
    /* 忽略 */
  }
}

const wakeReady = computed(() => Boolean(wakeProbeState.value?.ready))
const wakeReason = computed(() => String(wakeProbeState.value?.reason || ''))
const showUpdateNote = computed(() => Boolean(updateNote.value))

const platformSessions = ref<PlatformSession[]>([])
const platformBusy = ref('')
const diagnosticsOpen = ref(false)
const hasPlatformSection = computed(() => platformSessions.value.length > 0)

const UPDATE_CHECK_TIMEOUT_MS = 25 * 1000
let updateCheckTimer: ReturnType<typeof setTimeout> | null = null
const updatePending = ref(false)

const clearUpdateCheckTimer = () => {
  if (updateCheckTimer) {
    clearTimeout(updateCheckTimer)
    updateCheckTimer = null
  }
}

const applyUpdateStatus = (payload: UpdatePayload) => {
  if (!payload || !payload.status) return
  if (payload.status !== 'checking') {
    updatePending.value = false
    clearUpdateCheckTimer()
  }
  switch (payload.status) {
    case 'checking':
      updateNote.value = t('desktopDevice.updateChecking')
      break
    case 'available':
      updateNote.value = t('desktopDevice.updateFound', { version: payload.version || '' })
      break
    case 'downloaded':
      updateNote.value = t('desktopDevice.updateDownloaded')
      break
    case 'not-available':
      if (payload.manual) updateNote.value = t('desktopDevice.updateUpToDate')
      break
    case 'disabled':
      updateNote.value = t('desktopDevice.updateDisabled')
      break
    case 'error':
      updateNote.value = t('desktopDevice.updateCheckFailed')
      break
    default:
      break
  }
}

const refreshWake = async () => {
  if (!desktopApi?.wakeStatus) return
  try {
    const status = await desktopApi.wakeStatus()
    wakeEnabled.value = Boolean(status?.enabled)
    wakeRunning.value = Boolean(status?.running)
    wakeKeyword.value = String(status?.keyword || '小钰小钰')
    wakeKeywordDraft.value = wakeKeyword.value
    wakeEngine.value = String(status?.engine || 'sherpa_kws')
  } catch {
    // 桌面桥未就绪时保持默认展示
  }
  if (desktopApi?.wakeProbe) {
    try {
      wakeProbeState.value = await desktopApi.wakeProbe()
    } catch {
      wakeProbeState.value = { ready: false, reason: t('desktopDevice.wakeProbeFailed') }
    }
  }
}

const refreshPlatformSessions = async () => {
  if (!desktopApi?.platformSessions) return
  try {
    const data = await desktopApi.platformSessions()
    platformSessions.value = (data?.sessions || []).filter((item) => item.enabled)
  } catch {
    // 登录态查询不是关键路径，失败保持现状
  }
}

const toggleWake = async () => {
  if (!desktopApi || wakeBusy.value) return
  wakeBusy.value = true
  try {
    if (wakeEnabled.value) {
      const status = await desktopApi.wakeDisable()
      wakeEnabled.value = Boolean(status?.enabled)
      wakeRunning.value = Boolean(status?.running)
    } else {
      if (!wakeReady.value) {
        Message.warning(wakeReason.value || t('desktopDevice.wakeNotReady'))
        return
      }
      const status = await desktopApi.wakeEnable(wakeKeywordDraft.value)
      wakeEnabled.value = Boolean(status?.enabled)
      wakeRunning.value = Boolean(status?.running)
      wakeKeyword.value = String(status?.keyword || wakeKeywordDraft.value)
      Message.success(t('desktopDevice.wakeEnabledToast'))
    }
  } catch {
    Message.error(t('desktopDevice.wakeToggleFailed'))
  } finally {
    wakeBusy.value = false
  }
}

const saveWakeKeyword = async () => {
  if (!desktopApi?.wakeConfigure || wakeBusy.value) return
  const keyword = wakeKeywordDraft.value.trim()
  if (!keyword) {
    Message.warning(t('desktopDevice.wakeKeywordRequired'))
    return
  }
  wakeBusy.value = true
  try {
    const status = await desktopApi.wakeConfigure(keyword)
    wakeKeyword.value = String(status?.keyword || keyword)
    wakeKeywordDraft.value = wakeKeyword.value
    Message.success(t('desktopDevice.wakeKeywordSaved'))
    await refreshWake()
  } catch {
    Message.error(t('desktopDevice.wakeKeywordSaveFailed'))
  } finally {
    wakeBusy.value = false
  }
}

// ---------------------------------------------------------------------
// 声纹：云端只存向量（跨设备），提取/比对在本机 worker（音频不出设备）
// ---------------------------------------------------------------------
const voiceprintCloud = ref<VoiceprintStatus>({
  enrolled: false,
  model_name: '',
  dimension: 0,
  updated_at: null,
})
const voiceprintLocalCached = ref(false)
const voiceprintBusy = ref(false)
const voiceprintRecording = ref(false)
const voiceprintSyncing = ref(false)
const voiceprintVerifying = ref(false)
const voiceprintLastScore = ref<number | null>(null)
const voiceprintSupported = computed(
  () => Boolean(desktopApi?.voiceprintEnroll) && Boolean(wakeProbeState.value?.voiceprint_ready),
)
const voiceprintReason = computed(() =>
  String(wakeProbeState.value?.voiceprint_reason || ''),
)
/** 云端已录入但本机未缓存（换机/重装）——需要提示同步 */
const voiceprintNeedsSync = computed(
  () =>
    voiceprintCloud.value.enrolled &&
    !voiceprintLocalCached.value &&
    !voiceprintSyncing.value,
)
const VOICEPRINT_RECORD_MS = 4000
let voiceprintRecorder: AudioRecorderLike | null = null
let voiceprintRecordTimer: ReturnType<typeof window.setTimeout> | null = null

const refreshVoiceprintLocal = async () => {
  if (!desktopApi?.voiceprintStatus) return
  try {
    const status = await desktopApi.voiceprintStatus()
    voiceprintLocalCached.value = Boolean(status?.voiceprint_cached)
  } catch {
    // worker 尚未启动/旧版本：保持未知（false），不影响云端状态展示
  }
}

const refreshVoiceprintCloud = async () => {
  try {
    const resp = await getVoiceprintStatus()
    voiceprintCloud.value = resp.data
  } catch {
    // 未登录/接口失败时保持空状态
  }
}

/** 从云端拉取向量的本机缓存（跨设备生效的关键一步） */
const syncVoiceprintToLocal = async (options: { silent?: boolean } = {}) => {
  if (!desktopApi?.voiceprintCache || voiceprintSyncing.value) return
  voiceprintSyncing.value = true
  try {
    const resp = await getVoiceprintVector()
    const result = await desktopApi.voiceprintCache(resp.data.embedding)
    voiceprintLocalCached.value = Boolean(result?.voiceprint_cached)
    if (!result?.ok) throw new Error(result?.error || 'cache_failed')
    if (!options.silent) Message.success(t('desktopDevice.voiceprintSynced'))
  } catch (error) {
    if (!options.silent) {
      Message.error(getErrorMessage(error, t('desktopDevice.voiceprintSyncFailed')))
    }
  } finally {
    voiceprintSyncing.value = false
  }
}

const blobToBytes = async (blob: Blob): Promise<Uint8Array> =>
  new Uint8Array(await blob.arrayBuffer())

const stopVoiceprintRecording = async (): Promise<Blob | null> => {
  if (voiceprintRecordTimer) {
    clearTimeout(voiceprintRecordTimer)
    voiceprintRecordTimer = null
  }
  if (!voiceprintRecorder) return null
  const recorder = voiceprintRecorder
  voiceprintRecorder = null
  voiceprintRecording.value = false
  try {
    await recorder.stop()
    return recorder.getWAVBlob()
  } catch {
    return null
  }
}

const startVoiceprintRecording = async (): Promise<Blob | null> => {
  if (voiceprintRecording.value) return null
  try {
    voiceprintRecorder = createAudioRecorder()
    await voiceprintRecorder.start()
    voiceprintRecording.value = true
    return await new Promise<Blob | null>((resolve) => {
      voiceprintRecordTimer = setTimeout(async () => {
        resolve(await stopVoiceprintRecording())
      }, VOICEPRINT_RECORD_MS)
    })
  } catch (error) {
    voiceprintRecording.value = false
    voiceprintRecorder = null
    Message.error(getErrorMessage(error, t('desktopDevice.voiceprintMicFailed')))
    return null
  }
}

/** 录入：录音 → 本机提取 → 上传云端 → 写入本机缓存 */
const enrollVoiceprint = async () => {
  if (!desktopApi?.voiceprintEnroll || voiceprintBusy.value) return
  voiceprintBusy.value = true
  try {
    Message.info(t('desktopDevice.voiceprintRecordingHint'))
    const blob = await startVoiceprintRecording()
    if (!blob) return
    const result = await desktopApi.voiceprintEnroll(await blobToBytes(blob))
    if (!result?.ok || !result.embedding) {
      throw new Error(result?.error || 'enroll_failed')
    }
    await saveVoiceprint({
      embedding: result.embedding,
      dimension: Number(result.dimension || 0),
      model_name: String(result.model_name || ''),
      sample_count: 1,
    })
    await refreshVoiceprintCloud()
    await syncVoiceprintToLocal({ silent: true })
    voiceprintLocalCached.value = true
    voiceprintLastScore.value = null
    Message.success(t('desktopDevice.voiceprintEnrolled'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('desktopDevice.voiceprintEnrollFailed')))
  } finally {
    voiceprintBusy.value = false
  }
}

/** 试一下：录一段 → 与已缓存向量比对（帮助用户确认阈值是否合适） */
const testVoiceprint = async () => {
  if (!desktopApi?.voiceprintVerify || voiceprintVerifying.value) return
  if (!voiceprintLocalCached.value) {
    Message.warning(t('desktopDevice.voiceprintNotSynced'))
    return
  }
  voiceprintVerifying.value = true
  try {
    Message.info(t('desktopDevice.voiceprintVerifyHint'))
    const blob = await startVoiceprintRecording()
    if (!blob) return
    const result = await desktopApi.voiceprintVerify(await blobToBytes(blob))
    if (!result?.ok) throw new Error(result?.error || 'verify_failed')
    voiceprintLastScore.value = Number(result.score || 0)
    if (result.pass) Message.success(t('desktopDevice.voiceprintVerifyPass'))
    else Message.warning(t('desktopDevice.voiceprintVerifyFail'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('desktopDevice.voiceprintVerifyFailed')))
  } finally {
    voiceprintVerifying.value = false
  }
}

/** 删除：云端 + 本机缓存（幂等） */
const removeVoiceprint = async () => {
  if (voiceprintBusy.value) return
  voiceprintBusy.value = true
  try {
    await deleteVoiceprint()
    await desktopApi?.voiceprintClearLocal?.()
    voiceprintCloud.value = { enrolled: false, model_name: '', dimension: 0, updated_at: null }
    voiceprintLocalCached.value = false
    voiceprintLastScore.value = null
    Message.success(t('desktopDevice.voiceprintDeleted'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('desktopDevice.voiceprintDeleteFailed')))
  } finally {
    voiceprintBusy.value = false
  }
}

const toggleLaunchAtLogin = async () => {
  if (!desktopApi) return
  const next = !launchAtLogin.value
  try {
    await desktopApi.setLaunchAtLogin(next)
    launchAtLogin.value = next
  } catch {
    // 设置失败时保持原状态
  }
}

const checkUpdate = async () => {
  if (!desktopApi || updating.value) return
  updating.value = true
  updatePending.value = true
  updateNote.value = t('desktopDevice.updateChecking')
  clearUpdateCheckTimer()
  updateCheckTimer = setTimeout(() => {
    updateCheckTimer = null
    if (updatePending.value) {
      updatePending.value = false
      updateNote.value = t('desktopDevice.updateCheckTimeout')
    }
  }, UPDATE_CHECK_TIMEOUT_MS)
  try {
    const result = await desktopApi.checkForUpdates()
    if (!result?.ok) {
      updatePending.value = false
      clearUpdateCheckTimer()
      updateNote.value =
        result?.reason === 'updater_disabled'
          ? t('desktopDevice.updateUnavailable')
          : t('desktopDevice.updateCheckFailed')
      return
    }
    // 成功时由 desktop:update-status 事件回填
  } catch {
    updatePending.value = false
    clearUpdateCheckTimer()
    updateNote.value = t('desktopDevice.updateCheckFailed')
  } finally {
    updating.value = false
  }
}

const logoutPlatform = async (platform: string) => {
  if (!desktopApi?.platformLogout) return
  platformBusy.value = platform
  try {
    await desktopApi.platformLogout(platform)
    Message.success(t('desktopDevice.platformLogoutDone'))
  } finally {
    platformBusy.value = ''
    await refreshPlatformSessions()
  }
}

onMounted(async () => {
  if (!desktopApi) return
  void refreshPlatformSessions()
  void refreshWake()
  void refreshForeground()
  // 声纹：读云端状态与本机缓存；云端已录入而本机未缓存时自动同步（跨设备关键一步）
  void (async () => {
    await refreshVoiceprintCloud()
    await refreshVoiceprintLocal()
    if (voiceprintCloud.value.enrolled && !voiceprintLocalCached.value) {
      await syncVoiceprintToLocal({ silent: true })
    }
  })()
  // 订阅状态：覆盖层上点「停止操作」也会改会话状态，设置页要跟着变
  if (desktopApi.computerForeground?.onStateChange) {
    disposeForegroundState = desktopApi.computerForeground.onStateChange(applyForegroundState)
  }
  if (desktopApi.onUpdateStatus) {
    disposeUpdateStatus = desktopApi.onUpdateStatus(applyUpdateStatus)
  }
  try {
    const [status, versions, launch] = await Promise.all([
      desktopApi.workersStatus(),
      desktopApi.getWorkerVersions(),
      desktopApi.getLaunchAtLogin(),
    ])
    for (const [name, info] of Object.entries(status || {})) {
      workers.value[name] = { ...info }
    }
    for (const [name, info] of Object.entries(versions || {})) {
      const merged = { ...(workers.value[name] || {}), ...info }
      workers.value[name] = merged
    }
    launchAtLogin.value = Boolean(launch)
  } catch {
    // 桌面桥未就绪时静默降级
  }
})

onUnmounted(() => {
  if (disposeUpdateStatus) disposeUpdateStatus()
  if (disposeForegroundState) disposeForegroundState()
  clearUpdateCheckTimer()
  if (voiceprintRecordTimer) {
    clearTimeout(voiceprintRecordTimer)
    voiceprintRecordTimer = null
  }
})
</script>

<template>
  <div v-if="desktopApi" class="text-sm">
    <div class="text-xl font-bold text-text mb-2">{{ t('desktopDevice.title') }}</div>
    <div class="text-sm text-muted mb-6">{{ t('desktopDevice.subtitle') }}</div>

    <!-- 通用：开机自启 / 检查更新 -->
    <section class="mb-4 rounded-xl border border-border-c bg-surface px-4 py-3">
      <div class="mb-3 text-base font-semibold text-text">{{ t('desktopDevice.generalTitle') }}</div>
      <div class="flex items-center justify-between gap-3 py-2">
        <div>
          <div class="text-sm text-text">{{ t('desktopDevice.launchAtLogin') }}</div>
          <div class="text-xs text-muted">{{ t('desktopDevice.launchAtLoginHint') }}</div>
        </div>
        <a-switch :model-value="launchAtLogin" @change="toggleLaunchAtLogin" />
      </div>
      <div class="mt-2 flex flex-wrap items-center justify-between gap-3 border-t border-border-c pt-3">
        <div class="min-w-0">
          <div class="text-sm text-text">{{ t('desktopDevice.updateSection') }}</div>
          <div v-if="showUpdateNote" class="mt-1 text-xs text-muted">{{ updateNote }}</div>
        </div>
        <a-button size="small" :loading="updating" @click="checkUpdate">
          {{ t('desktopDevice.checkUpdate') }}
        </a-button>
      </div>
    </section>

    <!-- 语音唤醒 -->
    <section class="mb-4 rounded-xl border border-border-c bg-surface px-4 py-3">
      <div class="mb-1 flex items-start justify-between gap-3">
        <div>
          <div class="text-base font-semibold text-text">{{ t('desktopDevice.wakeTitle') }}</div>
          <div class="mt-1 text-xs text-muted">{{ t('desktopDevice.wakeHint') }}</div>
        </div>
        <a-switch
          :model-value="wakeEnabled"
          :loading="wakeBusy"
          :disabled="!wakeEnabled && !wakeReady"
          @change="toggleWake"
        />
      </div>

      <div class="mt-3 flex flex-wrap items-center gap-2">
        <span class="text-sm text-text">{{ t('desktopDevice.wakeKeywordLabel') }}</span>
        <a-select
          v-model="wakeKeywordDraft"
          size="small"
          class="w-[220px]"
          :disabled="wakeBusy"
          @change="saveWakeKeyword"
        >
          <a-option v-for="item in WAKE_KEYWORD_OPTIONS" :key="item" :value="item">
            {{ item }}
          </a-option>
        </a-select>
      </div>

      <div class="mt-3 flex flex-wrap items-center gap-2 text-xs">
        <span
          class="inline-flex items-center gap-1 rounded-full px-2 py-0.5"
          :class="
            wakeRunning
              ? 'bg-emerald-50 text-emerald-700'
              : wakeReady
                ? 'bg-slate-100 text-slate-600'
                : 'bg-amber-50 text-amber-700'
          "
        >
          {{
            wakeRunning
              ? t('desktopDevice.wakeStatusListening')
              : wakeReady
                ? t('desktopDevice.wakeStatusIdle')
                : t('desktopDevice.wakeStatusNotReady')
          }}
        </span>
        <span class="text-muted">{{ t('desktopDevice.wakeEngineLabel') }}：{{ wakeEngine }}</span>
      </div>
      <div v-if="!wakeReady && wakeReason" class="mt-2 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">
        {{ wakeReason }}
      </div>
      <!-- 声纹（可选）：默认关闭；开启后仅本人可唤醒。云端只存向量、跨设备同步 -->
      <div v-if="voiceprintSupported" class="mt-3 border-t border-border-c pt-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="min-w-0">
            <div class="text-sm text-text">{{ t('desktopDevice.voiceprintTitle') }}</div>
            <div class="mt-1 text-xs text-muted">{{ t('desktopDevice.wakeVoiceprintHint') }}</div>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <a-button
              v-if="!voiceprintCloud.enrolled"
              size="small"
              :loading="voiceprintBusy || voiceprintRecording"
              :disabled="voiceprintBusy"
              @click="enrollVoiceprint"
            >
              {{ voiceprintRecording ? t('desktopDevice.voiceprintRecording') : t('desktopDevice.voiceprintEnroll') }}
            </a-button>
            <template v-else>
              <a-button
                size="small"
                :loading="voiceprintBusy || voiceprintRecording"
                :disabled="voiceprintBusy"
                @click="enrollVoiceprint"
              >
                {{ voiceprintRecording ? t('desktopDevice.voiceprintRecording') : t('desktopDevice.voiceprintReEnroll') }}
              </a-button>
              <a-button
                size="small"
                :loading="voiceprintVerifying || voiceprintRecording"
                :disabled="voiceprintBusy || !voiceprintLocalCached"
                @click="testVoiceprint"
              >
                {{ voiceprintVerifying ? t('desktopDevice.voiceprintVerifying') : t('desktopDevice.voiceprintTest') }}
              </a-button>
              <a-button size="small" status="danger" :disabled="voiceprintBusy" @click="removeVoiceprint">
                {{ t('desktopDevice.voiceprintDelete') }}
              </a-button>
            </template>
          </div>
        </div>
        <div class="mt-2 flex flex-wrap items-center gap-2 text-xs">
          <span
            class="inline-flex items-center gap-1 rounded-full px-2 py-0.5"
            :class="
              voiceprintCloud.enrolled
                ? 'bg-emerald-50 text-emerald-700'
                : 'bg-slate-100 text-slate-600'
            "
          >
            {{
              voiceprintCloud.enrolled
                ? t('desktopDevice.voiceprintStatusEnrolled')
                : t('desktopDevice.voiceprintStatusNone')
            }}
          </span>
          <span v-if="voiceprintCloud.enrolled" class="text-muted">
            {{
              voiceprintLocalCached
                ? t('desktopDevice.voiceprintLocalSynced')
                : t('desktopDevice.voiceprintLocalNotSynced')
            }}
          </span>
          <a-button
            v-if="voiceprintNeedsSync"
            size="mini"
            :loading="voiceprintSyncing"
            @click="syncVoiceprintToLocal({})"
          >
            {{ t('desktopDevice.voiceprintSyncNow') }}
          </a-button>
          <span v-if="voiceprintLastScore !== null" class="text-muted">
            {{ t('desktopDevice.voiceprintScore', { score: voiceprintLastScore.toFixed(2) }) }}
          </span>
        </div>
        <div v-if="voiceprintReason" class="mt-2 text-xs text-amber-700">{{ voiceprintReason }}</div>
      </div>
    </section>

    <!-- 电脑接管（2026-12-10）：默认后台控制，做不到才自动降级到前台 GUI -->
    <section v-if="foregroundAvailable" class="mb-4 rounded-xl border border-border-c bg-surface px-4 py-3">
      <div class="mb-1 flex items-start justify-between gap-3">
        <div class="min-w-0">
          <div class="text-base font-semibold text-text">{{ t('desktopDevice.foregroundTitle') }}</div>
          <div class="mt-1 text-xs text-muted">{{ t('desktopDevice.foregroundHint') }}</div>
        </div>
        <a-switch
          :model-value="foregroundAllowed"
          :loading="foregroundBusy"
          @change="(value: boolean | string | number) => toggleForegroundAllowed(Boolean(value))"
        />
      </div>
      <div v-if="guiActiveNow" class="mt-2 flex items-center justify-between gap-3">
        <span class="flex items-center gap-2 text-xs text-muted">
          <span class="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-brand" />
          {{ t('desktopDevice.foregroundRunning') }}
        </span>
        <a-button size="mini" @click="stopGuiNow">{{ t('desktopDevice.foregroundStop') }}</a-button>
      </div>
      <div class="mt-2 text-xs text-muted">{{ t('desktopDevice.foregroundSafetyHint') }}</div>
    </section>

    <section v-if="hasPlatformSection" class="mb-4 rounded-xl border border-border-c bg-surface px-4 py-3">
      <div class="mb-1 text-base font-semibold text-text">{{ t('desktopDevice.platformSection') }}</div>
      <div class="mb-2 text-xs text-muted">{{ t('desktopDevice.platformHintChatOnly') }}</div>
      <div class="flex flex-col gap-2">
        <div
          v-for="item in platformSessions"
          :key="item.platform"
          class="flex items-center justify-between gap-3 border-t border-border-c pt-2 first:border-t-0 first:pt-0"
        >
          <div class="min-w-0">
            <span class="text-sm font-medium text-text">{{ item.name }}</span>
            <span class="ml-2 text-xs" :class="item.logged_in ? 'text-emerald-600' : 'text-muted'">
              {{
                item.logged_in
                  ? t('desktopDevice.platformLoggedIn')
                  : t('desktopDevice.platformNotLoggedIn')
              }}
            </span>
            <span v-if="item.status === 'expired'" class="ml-2 text-xs text-amber-600">
              {{ t('desktopDevice.platformExpired') }}
            </span>
          </div>
          <a-button
            v-if="item.logged_in"
            size="mini"
            :loading="platformBusy === item.platform"
            @click="logoutPlatform(item.platform)"
          >
            {{ t('desktopDevice.platformLogout') }}
          </a-button>
        </div>
      </div>
    </section>

    <!-- 诊断（折叠）：worker 进程与 pid，排障用 -->
    <section class="rounded-xl border border-border-c bg-surface px-4 py-3">
      <button
        type="button"
        class="flex w-full items-center justify-between gap-3 text-left"
        :aria-expanded="diagnosticsOpen"
        @click="diagnosticsOpen = !diagnosticsOpen"
      >
        <span class="text-base font-semibold text-text">{{ t('desktopDevice.diagnosticsTitle') }}</span>
        <span class="text-xs text-muted">{{ diagnosticsOpen ? t('desktopDevice.diagnosticsHide') : t('desktopDevice.diagnosticsShow') }}</span>
      </button>
      <div v-if="diagnosticsOpen" class="mt-3 flex flex-col gap-1.5">
        <div
          v-for="(worker, name) in workers"
          :key="name"
          class="flex items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-xs"
          :class="worker.running ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-500'"
        >
          <span class="flex items-center gap-2">
            <span class="font-medium">{{ name }}</span>
            <span v-if="worker.version">{{ t('desktopDevice.version') }} {{ worker.version }}</span>
            <span v-if="!worker.running">{{ t('desktopDevice.stopped') }}</span>
          </span>
          <span v-if="worker.pid" class="text-[10px] opacity-70">pid {{ worker.pid }}</span>
        </div>
      </div>
    </section>
  </div>
</template>
