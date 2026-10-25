<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

const { t } = useI18n()

type WorkerInfo = { running: boolean; pid?: number; version?: string | null }
type UpdateStatus = 'checking' | 'available' | 'not-available' | 'downloaded' | 'error' | 'disabled'
type UpdatePayload = {
  status: UpdateStatus
  version?: string | null
  releaseNotes?: string
  manual?: boolean
}
type DesktopApi = {
  workersStatus: () => Promise<Record<string, WorkerInfo>>
  getWorkerVersions: () => Promise<Record<string, WorkerInfo>>
  getLaunchAtLogin: () => Promise<boolean>
  setLaunchAtLogin: (enabled: boolean) => Promise<unknown>
  checkForUpdates: () => Promise<{ ok: boolean; reason?: string }>
  onUpdateStatus: (callback: (payload: UpdatePayload) => void) => () => void
  recycleList: (payload: Record<string, unknown>) => Promise<{ entries?: Array<Record<string, unknown>> }>
  recycleRestore: (payload: Record<string, unknown>) => Promise<unknown>
  wakeStatus: () => Promise<{ running: boolean }>
  wakeEnable: () => Promise<boolean>
  wakeDisable: () => Promise<boolean>
  platformLogin: (platform: string) => Promise<{ ok: boolean; platform?: string; reason?: string }>
  platformLogout: (platform: string) => Promise<{ ok: boolean; platform?: string; reason?: string }>
  platformSessions: () => Promise<{
    platforms?: Array<{ key: string; name: string }>
    sessions?: Array<{ platform: string; name: string; enabled: boolean; logged_in: boolean; status: string }>
  }>
}
const desktopApi = (window as unknown as { yujianwoDesktop?: DesktopApi }).yujianwoDesktop

const available = computed(() => Boolean(desktopApi))
const workers = ref<Record<string, WorkerInfo>>({})
const recycleItems = ref<Array<Record<string, unknown>>>([])
const wakeOn = ref(false)
const restoringId = ref('')
const launchAtLogin = ref(false)
const updating = ref(false)
const updateNote = ref('')
let disposeUpdateStatus: (() => void) | null = null

// 检查更新的前端兜底：主进程若因异常/网络挂起未回推终态，25s 后本地重置文案，
// 保证按钮不会永久停在「正在检查更新」（双保险，主进程侧已有看门狗与终态回推）。
const UPDATE_CHECK_TIMEOUT_MS = 25 * 1000
let updateCheckTimer: ReturnType<typeof setTimeout> | null = null
const updatePending = ref(false)

// 平台登录态（小红书等）：登录窗口由主进程打开（真实浏览器 + persist 分区），
// 这里只负责触发与展示状态——服务端是登录态的唯一事实源（脱敏查询）。
type PlatformSession = { platform: string; name: string; enabled: boolean; logged_in: boolean; status: string }
const platformSessions = ref<PlatformSession[]>([])
const platformBusy = ref('')
const platformNote = ref('')

const refreshPlatformSessions = async () => {
  if (!desktopApi?.platformSessions) return
  try {
    const data = await desktopApi.platformSessions()
    platformSessions.value = (data?.sessions || []).filter((item) => item.enabled)
  } catch {
    // 读取失败保持现状（登录态查询不是关键路径）
  }
}

const loginPlatform = async (platform: string) => {
  if (!desktopApi?.platformLogin) {
    platformNote.value = t('desktopDevice.platformUnavailable')
    return
  }
  platformBusy.value = platform
  platformNote.value = t('desktopDevice.platformLoginOpening')
  try {
    const result = await desktopApi.platformLogin(platform)
    if (result?.ok) {
      platformNote.value = t('desktopDevice.platformLoginSuccess')
    } else if (result?.reason === 'window_closed') {
      platformNote.value = t('desktopDevice.platformLoginClosed')
    } else {
      platformNote.value = t('desktopDevice.platformLoginFailed', {
        reason: result?.reason || 'unknown',
      })
    }
  } finally {
    platformBusy.value = ''
    await refreshPlatformSessions()
  }
}

const logoutPlatform = async (platform: string) => {
  if (!desktopApi?.platformLogout) return
  platformBusy.value = platform
  try {
    await desktopApi.platformLogout(platform)
    platformNote.value = t('desktopDevice.platformLogoutDone')
  } finally {
    platformBusy.value = ''
    await refreshPlatformSessions()
  }
}

const clearUpdateCheckTimer = () => {
  if (updateCheckTimer) {
    clearTimeout(updateCheckTimer)
    updateCheckTimer = null
  }
}

// 「检查更新」按钮的即时反馈：主进程按状态广播 desktop:update-status，
// 这里映射为文案——否则按钮会永远停在「正在检查」。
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
      // 自动巡检每天都会 not-available，仅手动检查才提示「已是最新」，避免噪音
      if (payload.manual) updateNote.value = t('desktopDevice.updateUpToDate')
      break
    case 'disabled':
      // 管理员未开启更新推送：手动检查时明确告知，而非静默无响应
      updateNote.value = t('desktopDevice.updateDisabled')
      break
    case 'error':
      updateNote.value = t('desktopDevice.updateCheckFailed')
      break
    default:
      break
  }
}

const loadRecycle = async () => {
  if (!desktopApi) return
  try {
    const resp = await desktopApi.recycleList({ only_restorable: true })
    recycleItems.value = resp?.entries || []
  } catch {
    recycleItems.value = []
  }
}

onMounted(async () => {
  void refreshPlatformSessions()
  if (!desktopApi) return
  // 订阅更新状态：让「检查更新」按钮即时显示结果（检查中/已是最新/发现新版本/已就绪/失败）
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
    const wake = await desktopApi.wakeStatus()
    wakeOn.value = Boolean(wake?.running)
    await loadRecycle()
  } catch {
    // 桌面桥未就绪时静默降级
  }
})

const restoreEntry = async (entry: Record<string, unknown>) => {
  if (!desktopApi) return
  const entryId = String(entry.entry_id || '')
  if (!entryId) return
  restoringId.value = entryId
  try {
    await desktopApi.recycleRestore({ entry_id: entryId })
    await loadRecycle()
  } finally {
    restoringId.value = ''
  }
}

const toggleWake = async () => {
  if (!desktopApi) return
  try {
    if (wakeOn.value) {
      await desktopApi.wakeDisable()
      wakeOn.value = false
    } else {
      await desktopApi.wakeEnable()
      wakeOn.value = true
    }
  } catch {
    // 唤醒词依赖缺失时保持原状态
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
        result?.reason === 'updater_disabled' ? t('desktopDevice.updateUnavailable') : t('desktopDevice.updateCheckFailed')
      return
    }
    // 成功时结果由 desktop:update-status 事件回填（已订阅），此处不再覆盖为「正在检查」
  } catch {
    updatePending.value = false
    clearUpdateCheckTimer()
    updateNote.value = t('desktopDevice.updateCheckFailed')
  } finally {
    updating.value = false
  }
}

onUnmounted(() => {
  if (disposeUpdateStatus) disposeUpdateStatus()
  clearUpdateCheckTimer()
})
</script>

<template>
  <div v-if="available" class="border rounded-lg bg-white/70 backdrop-blur px-3 py-2 text-sm">
    <div class="flex items-center justify-between gap-2">
      <div class="font-medium">{{ t('desktopDevice.title') }}</div>
      <a-button size="mini" :type="wakeOn ? 'primary' : 'text'" @click="toggleWake">
        {{ wakeOn ? t('desktopDevice.wakeOn') : t('desktopDevice.wakeOff') }}
      </a-button>
    </div>
    <div class="mt-1.5 flex flex-col gap-1.5">
      <div
        v-for="(worker, name) in workers"
        :key="name"
        class="flex items-center justify-between gap-2 rounded px-1.5 py-0.5 text-xs"
        :class="worker.running ? 'bg-green-100 text-green-700' : 'bg-gray-100 text-gray-500'"
      >
        <span class="flex items-center gap-1">
          <span class="font-medium">{{ name }}</span>
          <span v-if="worker.version">{{ t('desktopDevice.version') }} {{ worker.version }}</span>
          <span v-if="!worker.running">{{ t('desktopDevice.stopped') }}</span>
        </span>
        <span v-if="worker.pid" class="text-[10px] opacity-70">pid {{ worker.pid }}</span>
      </div>
    </div>
    <div class="mt-2 flex items-center justify-between gap-2 rounded bg-white/60 px-2 py-1.5 text-xs">
      <span>{{ t('desktopDevice.launchAtLogin') }}</span>
      <a-switch size="small" :model-value="launchAtLogin" @change="toggleLaunchAtLogin" />
    </div>
    <div class="mt-2 flex items-center justify-between gap-2 rounded bg-white/60 px-2 py-1.5 text-xs">
      <a-button size="mini" :loading="updating" @click="checkUpdate">
        {{ t('desktopDevice.checkUpdate') }}
      </a-button>
      <span v-if="updateNote" class="text-[10px] text-gray-500">{{ updateNote }}</span>
    </div>
    <div v-if="platformSessions.length > 0" class="mt-2 rounded bg-white/60 px-2 py-1.5">
      <div class="text-xs text-gray-500">{{ t('desktopDevice.platformSection') }}</div>
      <div class="mt-1 flex flex-col gap-1">
        <div
          v-for="item in platformSessions"
          :key="item.platform"
          class="flex items-center justify-between gap-2 text-xs"
        >
          <span class="flex items-center gap-1">
            <span class="font-medium">{{ item.name }}</span>
            <span :class="item.logged_in ? 'text-green-600' : 'text-gray-400'">
              {{ item.logged_in ? t('desktopDevice.platformLoggedIn') : t('desktopDevice.platformNotLoggedIn') }}
            </span>
            <span v-if="item.status === 'expired'" class="text-amber-600">
              {{ t('desktopDevice.platformExpired') }}
            </span>
          </span>
          <a-button
            v-if="!item.logged_in"
            size="mini"
            :loading="platformBusy === item.platform"
            @click="loginPlatform(item.platform)"
          >
            {{ t('desktopDevice.platformLogin') }}
          </a-button>
          <a-button
            v-else
            size="mini"
            :loading="platformBusy === item.platform"
            @click="logoutPlatform(item.platform)"
          >
            {{ t('desktopDevice.platformLogout') }}
          </a-button>
        </div>
      </div>
      <div class="mt-1 text-[10px] text-gray-500">{{ t('desktopDevice.platformHint') }}</div>
      <div v-if="platformNote" class="mt-1 text-[10px] text-gray-500">{{ platformNote }}</div>
    </div>
    <div v-if="recycleItems.length > 0" class="mt-2">
      <div class="mb-1 text-xs text-gray-500">{{ t('desktopDevice.recoverable') }}</div>
      <div class="max-h-32 overflow-y-auto space-y-1">
        <div
          v-for="entry in recycleItems"
          :key="String(entry.entry_id || '')"
          class="flex items-center justify-between gap-2 rounded bg-white px-2 py-1 text-xs"
        >
          <span class="truncate">{{ String(entry.original_path || entry.relative_path || '') }}</span>
          <a-button
            size="mini"
            :loading="restoringId === String(entry.entry_id || '')"
            @click="restoreEntry(entry)"
          >
            {{ t('desktopDevice.restore') }}
          </a-button>
        </div>
      </div>
    </div>
  </div>
</template>
