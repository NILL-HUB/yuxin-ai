<template>
  <div class="wm">
    <div class="wm-scroll">
      <div class="wm-card">
        <span class="wm-ava">{{ initial }}</span>
        <div class="wm-main">
          <div class="wm-name">{{ accountStore.account.name || '-' }}</div>
          <div class="wm-meta">{{ membershipLabel }}<template v-if="creditsLabel"> · {{ creditsLabel }}</template></div>
        </div>
      </div>

      <div class="wm-section">
        <div class="wm-section-title">{{ t('widget.mine.appearance') }}</div>
        <div class="wm-card2">
          <div class="wm-row">
            <span class="wm-row-label">{{ t('widget.mine.themeScheme') }}</span>
            <div class="wm-chips">
              <button
                v-for="scheme in THEME_SCHEMES"
                :key="scheme.id"
                type="button"
                class="wm-chip"
                :class="{ on: currentScheme === scheme.id }"
                @click="pickScheme(scheme.id)"
              >
                {{ t(scheme.labelKey) }}
              </button>
            </div>
          </div>
          <div class="wm-row">
            <span class="wm-row-label">{{ t('widget.mine.themeMode') }}</span>
            <div class="wm-chips">
              <button type="button" class="wm-chip" :class="{ on: !currentDark }" @click="pickDark(false)">
                {{ t('settings.appearance.modes.light') }}
              </button>
              <button type="button" class="wm-chip" :class="{ on: currentDark }" @click="pickDark(true)">
                {{ t('settings.appearance.modes.dark') }}
              </button>
            </div>
          </div>
          <!--
            背景填充（2026-12-03）：调的是**背景底色浓淡**，不是整体透明度。
            100% = 完整主题底色；0% = 背景填充消失，只剩毛玻璃模糊 + 边框 + 内高光，
            文字依然清晰（即"纯玻璃组件"）。仅桌面客户端有组件形态，Web 隐藏。
          -->
          <template v-if="opacityAdjustable">
            <div class="wm-row">
              <span class="wm-row-label">{{ t('widget.mine.panelOpacity') }}</span>
              <span class="wm-row-value">{{ Math.round(panelOpacity * 100) }}%</span>
            </div>
            <div class="wm-opacity">
              <a-slider
                :model-value="panelOpacity"
                :min="0"
                :max="1"
                :step="0.05"
                :show-tooltip="false"
                @change="(value: number | [number, number]) => emit('opacityChange', Number(value))"
              />
              <p class="wm-opacity-hint">{{ t('widget.mine.panelOpacityHint') }}</p>
            </div>
          </template>
        </div>
      </div>

      <div class="wm-section">
        <div class="wm-card2">
          <button type="button" class="wm-row wm-row-btn" @click="emit('devices')">
            <span class="wm-row-label">{{ t('widget.mine.devices') }}</span>
            <span class="wm-row-value">{{ deviceLabel }}</span>
            <span class="wm-chev">›</span>
          </button>
          <button type="button" class="wm-row wm-row-btn" @click="emit('replay')">
            <span class="wm-row-label">{{ t('widget.mine.tutorial') }}</span>
            <span class="wm-chev">›</span>
          </button>
        </div>
      </div>

      <div class="wm-section">
        <button type="button" class="wm-full" @click="emit('fullPanel')">
          <span class="wm-full-main">
            <span class="wm-full-title">{{ t('widget.mine.fullPanel') }}</span>
            <span class="wm-full-sub">{{ t('widget.mine.fullPanelAction') }} →</span>
          </span>
        </button>
      </div>

      <button type="button" class="wm-logout" :disabled="loggingOut" @click="confirmLogout">
        {{ t('widget.mine.logout') }}
      </button>
      <p class="wm-hint">{{ t('widget.mine.modeHint') }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 组件 · 我的视图：会员/算力、外观（主题色系+明暗）、设备、教程、退出。
 * 只保留轻量项；账号安全/登录设备/知识库等重管理走完整面板（底部唯一入口）。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message, Modal } from '@arco-design/web-vue'

import { useAccountStore } from '@/shared/stores/account'
import { useCredentialStore } from '@/shared/stores/credential'
import { getMembershipSummary } from '@/shared/services/billing'
import { listDesktopDevices } from '@/shared/services/desktop-device'
import { getCurrentUser } from '@/shared/services/account'
import { logout } from '@/shared/services/auth'
import { THEME_SCHEMES, THEME_OPTIONS, getThemeOption, useTheme } from '@/shared/theme'

const props = withDefaults(
  defineProps<{
    visible?: boolean
    /** 是否显示「面板透明度」滑条（仅桌面客户端有组件形态，Web 端隐藏） */
    opacityAdjustable?: boolean
    /** 当前面板透明度（0.15–1，1=不透明） */
    panelOpacity?: number
  }>(),
  { visible: true, opacityAdjustable: false, panelOpacity: 1 },
)
const emit = defineEmits<{
  (event: 'replay'): void
  (event: 'fullPanel'): void
  (event: 'devices'): void
  (event: 'loggedOut'): void
  /** 面板透明度变化（0.15–1）；由宿主组件落盘到主进程 */
  (event: 'opacityChange', value: number): void
}>()

const { t } = useI18n()
const accountStore = useAccountStore()
const credentialStore = useCredentialStore()
const { themeId, setTheme } = useTheme()

/** 模板里直接用的两个 props（避免每处都写 props.xxx） */
const opacityAdjustable = computed(() => props.opacityAdjustable === true)
const panelOpacity = computed(() => Number(props.panelOpacity ?? 1))

const membershipLabel = ref('')
const creditsLabel = ref('')
const deviceLabel = ref('')
const loggingOut = ref(false)

const initial = computed(() => (accountStore.account.name || '?').trim().charAt(0))
const currentOption = computed(() => getThemeOption(themeId.value))
const currentScheme = computed(() => currentOption.value?.scheme || 'barbie')
const currentDark = computed(() => currentOption.value?.dark === true)

const pickScheme = (scheme: string) => {
  const option = THEME_OPTIONS.find((o) => o.scheme === scheme && o.dark === currentDark.value)
  if (option) setTheme(option.id)
}

const pickDark = (dark: boolean) => {
  const option = THEME_OPTIONS.find((o) => o.scheme === currentScheme.value && o.dark === dark)
  if (option) setTheme(option.id)
}

// 快速切换 tab 会反复触发 load（每次 2-3 个接口）：8s 内复用上次结果，
// 操作后的显式刷新用 force: true，避免切页瞬间形成请求风暴。
const LOAD_THROTTLE_MS = 8000
let lastLoadedAt = 0
const load = async (options: { force?: boolean } = {}) => {
  const now = Date.now()
  if (!options.force && now - lastLoadedAt < LOAD_THROTTLE_MS) return
  lastLoadedAt = now
  if (!accountStore.account.name) {
    try {
      const resp = await getCurrentUser()
      if (resp.data) accountStore.update(resp.data as never)
    } catch {
      /* 拉取失败不阻断 */
    }
  }
  try {
    const summary = await getMembershipSummary()
    const membership = summary?.membership
    membershipLabel.value =
      membership?.is_active && membership.plan?.name
        ? membership.plan.name
        : t('mobile.mine.freeUser')
    creditsLabel.value = t('mobile.mine.credits', {
      n: Number(summary?.credit_account?.balance ?? 0).toLocaleString(),
    })
  } catch {
    membershipLabel.value = t('mobile.mine.freeUser')
    creditsLabel.value = ''
  }
  try {
    const resp = await listDesktopDevices()
    const devices = resp.data || []
    const online = devices.filter((d) => d.status === 'online').length
    deviceLabel.value = `${devices.length} 台 · ${online} 在线`
  } catch {
    deviceLabel.value = ''
  }
}

const confirmLogout = () => {
  Modal.warning({
    title: t('mobile.mine.logoutConfirmTitle'),
    content: t('mobile.mine.logoutConfirmContent') || '',
    hideCancel: false,
    okText: t('widget.mine.logout'),
    cancelText: t('common.actions.cancel'),
    onOk: async () => {
      loggingOut.value = true
      try {
        await logout()
      } catch {
        /* 服务端吊销失败不阻塞本地退出 */
      } finally {
        credentialStore.clear()
        accountStore.clear()
        loggingOut.value = false
        Message.success(t('mobile.mine.logoutSuccess'))
        emit('loggedOut')
      }
    },
  })
}

watch(
  () => props.visible,
  (visible) => {
    if (visible) void load()
  },
)

onMounted(() => void load({ force: true }))
</script>

<style scoped>
.wm {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.wm-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 12px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.wm-card {
  display: flex;
  align-items: center;
  gap: 11px;
  padding: 12px;
  border-radius: 14px;
  background: color-mix(in srgb, var(--aicss-accent-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
  border: 1px solid var(--aicss-border);
}
.wm-ava {
  width: 44px;
  height: 44px;
  border-radius: 13px;
  background: linear-gradient(135deg, var(--aicss-accent), color-mix(in srgb, var(--aicss-accent) 55%, var(--color-white)));
  color: var(--color-white);
  font-size: 17px;
  font-weight: 800;
  display: grid;
  place-items: center;
}
.wm-main {
  min-width: 0;
}
.wm-name {
  font-size: 14px;
  font-weight: 800;
  color: var(--aicss-text);
}
.wm-meta {
  font-size: 11px;
  color: var(--aicss-muted);
  margin-top: 2px;
}
.wm-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.wm-section-title {
  padding: 4px 4px 0;
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  color: var(--aicss-subtle);
}
.wm-card2 {
  border: 1px solid var(--aicss-border);
  border-radius: 14px;
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
  overflow: hidden;
}
.wm-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 12px;
  border-bottom: 1px solid var(--aicss-border);
}
.wm-row:last-child {
  border-bottom: 0;
}
.wm-row-btn {
  width: 100%;
  border: 0;
  border-bottom: 1px solid var(--aicss-border);
  background: transparent;
  text-align: left;
  cursor: pointer;
  font: inherit;
}
.wm-row-btn:last-child {
  border-bottom: 0;
}
.wm-row-label {
  font-size: 12.5px;
  color: var(--aicss-text);
  flex: 0 0 auto;
}
.wm-row-value {
  margin-left: auto;
  font-size: 11px;
  color: var(--aicss-subtle);
}
.wm-chev {
  margin-left: auto;
  color: var(--aicss-subtle);
  font-size: 14px;
}
.wm-chips {
  margin-left: auto;
  display: flex;
  gap: 6px;
}
.wm-chip {
  height: 28px;
  padding: 0 12px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border-strong);
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
  color: var(--aicss-text-2);
  font: inherit;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.wm-chip.on {
  border-color: var(--aicss-accent);
  background: color-mix(in srgb, var(--aicss-accent-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
  color: var(--aicss-accent-text);
}
.wm-full {
  width: 100%;
  border: 1px solid var(--aicss-border);
  border-radius: 12px;
  background: color-mix(in srgb, var(--aicss-surface-2) calc(100% * var(--wv-bg-fill, 1)), transparent);
  padding: 11px 12px;
  text-align: left;
  cursor: pointer;
  font: inherit;
}
.wm-full-title {
  display: block;
  font-size: 11.5px;
  color: var(--aicss-text-2);
}
.wm-full-sub {
  display: block;
  margin-top: 3px;
  font-size: 11px;
  font-weight: 700;
  color: var(--aicss-accent-text);
}
.wm-logout {
  margin-top: 4px;
  height: 38px;
  border-radius: 10px;
  border: 1px solid var(--aicss-danger);
  background: transparent;
  color: var(--aicss-danger);
  font: inherit;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.wm-logout:disabled {
  opacity: 0.5;
}
.wm-hint {
  margin: 0;
  text-align: center;
  font-size: 10px;
  color: var(--aicss-subtle);
}

/* 面板透明度滑条：与上面的“色系/明暗”行保持同一内边距节奏 */
.wm-opacity {
  padding: 2px 12px 10px;
}

.wm-opacity-hint {
  margin: 2px 0 0;
  font-size: 10px;
  line-height: 1.4;
  color: var(--aicss-subtle);
}
</style>
