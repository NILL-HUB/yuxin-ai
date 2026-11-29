<template>
  <div class="m2-page">
    <MobileTopBar :title="t('mobile.mine.title')" back-to="/m/home" />

    <div class="m2-body">
      <button type="button" class="m2-card mm-user" @click="goSettings">
        <span class="mm-avatar">{{ accountInitial }}</span>
        <span class="mm-who">
          <span class="mm-name">{{ accountStore.account.name || '-' }}</span>
          <span class="mm-meta">
            {{ membershipLabel }}<template v-if="creditsLabel"> · {{ creditsLabel }}</template>
          </span>
        </span>
        <icon-right class="m2-row__chev" />
      </button>

      <section class="m2-section">
        <div class="m2-section__head">
          <span class="m2-section__title">{{ t('mobile.mine.sessionsSection') }}</span>
        </div>
        <div class="m2-card">
          <button
            v-for="item in placements"
            :key="item.device_id || 'cloud'"
            type="button"
            class="m2-row m2-row--button"
            @click="openPlace(item)"
          >
            <component
              :is="item.type === 'cloud' ? 'icon-message' : 'icon-computer'"
              class="m2-row__icon"
              :class="{ 'is-brand': item.type === 'cloud' }"
            />
            <span class="m2-row__label">{{ placeLabel(item) }}</span>
            <span class="m2-row__value">
              {{ t('mobile.mine.sessionCount', { count: item.count }) }}
            </span>
            <icon-right class="m2-row__chev" />
          </button>
          <div v-if="!placements.length" class="m2-empty m2-empty--sm">
            <icon-message class="m2-empty__icon" />
            <p class="m2-empty__title">{{ t('mobile.mine.sessionsEmpty') }}</p>
            <p class="m2-empty__hint">{{ t('mobile.mine.sessionsEmptyHint') }}</p>
          </div>
        </div>
        <p class="m2-note">{{ t('mobile.mine.sessionsRule') }}</p>
      </section>

      <!-- 设置：设备 / 外观 / 新手引导 -->
      <section class="m2-section">
        <div class="m2-section__head">
          <span class="m2-section__title">{{ t('mobile.mine.settingsSection') }}</span>
        </div>
        <div class="m2-card">
          <button type="button" class="m2-row m2-row--button" @click="goDevices">
            <icon-computer class="m2-row__icon" />
            <span class="m2-row__label">{{ t('mobile.mine.deviceManage') }}</span>
            <icon-right class="m2-row__chev" />
          </button>
          <button type="button" class="m2-row m2-row--button" @click="goSettings">
            <icon-sun class="m2-row__icon" />
            <span class="m2-row__label">{{ t('mobile.mine.appearance') }}</span>
            <span class="m2-row__value">{{ themeLabel }}</span>
            <icon-right class="m2-row__chev" />
          </button>
          <button
            v-if="isApp"
            type="button"
            class="m2-row m2-row--button"
            data-test="mobile-check-update"
            @click="handleCheckUpdate"
          >
            <icon-download class="m2-row__icon" />
            <span class="m2-row__label">{{ t('mobile.mine.checkUpdate') }}</span>
            <span v-if="appVersion" class="m2-row__value">v{{ appVersion }}</span>
            <icon-right class="m2-row__chev" />
          </button>
          <button type="button" class="m2-row m2-row--button" @click="restartOnboarding">
            <icon-question-circle class="m2-row__icon" />
            <span class="m2-row__label">{{ t('mobile.mine.replayOnboarding') }}</span>
            <icon-right class="m2-row__chev" />
          </button>
        </div>
      </section>

      <!-- 服务：会员中心 / 分享赚钱 -->
      <section class="m2-section">
        <div class="m2-section__head">
          <span class="m2-section__title">{{ t('mobile.mine.servicesSection') }}</span>
        </div>
        <div class="m2-card">
          <button type="button" class="m2-row m2-row--button" @click="goMembership">
            <icon-star class="m2-row__icon" />
            <span class="m2-row__label">{{ t('mobile.mine.membershipCenter') }}</span>
            <icon-right class="m2-row__chev" />
          </button>
          <button type="button" class="m2-row m2-row--button" @click="goReferral">
            <icon-share-alt class="m2-row__icon" />
            <span class="m2-row__label">{{ t('mobile.mine.referral') }}</span>
            <icon-right class="m2-row__chev" />
          </button>
        </div>
      </section>

      <!-- App 下载入口：手机上没法装 exe，**只展示 App**，不展示桌面客户端 -->
      <section v-if="downloads && downloads.android.available">
        <div class="m2-section__head">
          <span class="m2-section__title">{{ t('downloads.title') }}</span>
        </div>
        <div class="m2-card">
          <a
            v-if="downloads.android.available"
            class="m2-row m2-row--button"
            :href="downloads.android.url"
            target="_blank"
            rel="noopener noreferrer"
          >
            <icon-phone class="m2-row__icon" />
            <span class="m2-row__label">{{ t('downloads.androidTitle') }}</span>
            <span v-if="downloads.android.version" class="m2-row__value">
              {{ downloads.android.version }}
            </span>
            <icon-right class="m2-row__chev" />
          </a>
        </div>
      </section>

      <button
        type="button"
        class="m2-btn m2-btn--danger m2-btn--block"
        :disabled="loggingOut"
        @click="confirmLogout"
      >
        {{ t('mobile.mine.logout') }}
      </button>

      <!-- 站点备案（ICP + 公安备案）：合规要求全端可见 -->
      <site-filing-footer variant="block" class="mine-filing" />
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 「我的」页（2026-11-17 统一设计）：
 * 用户卡（→ 设置）+ 会话位置入口 + 设备/会话管理 + 外观/重播教程 + 会员 + 退出。
 * 会话位置规则不变：只列产生过会话的位置，云端置顶，清空后自动消失。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message, Modal } from '@arco-design/web-vue'
import { useAccountStore } from '@/shared/stores/account'
import { getConversationPlacements } from '@/shared/services/conversation'
import { getCurrentUser } from '@/shared/services/account'
import { getMembershipSummary } from '@/shared/services/billing'
import { getClientDownloads, type ClientDownloads } from '@/shared/services/client-downloads'
import {
  checkAppUpdate,
  formatBytes,
  getCurrentAppVersion,
  openUpdateUrl,
} from '@/shared/utils/app-update'
import { isNativeApp } from '@/shared/utils/native-bridge'
import SiteFilingFooter from '@/shared/components/SiteFilingFooter.vue'
import { logout } from '@/shared/services/auth'
import { useCredentialStore } from '@/shared/stores/credential'
import type { ConversationPlacement } from '@/shared/services/conversation'
import { THEME_OPTIONS, useTheme } from '@/shared/theme'
import { useMobileShell } from './use-mobile-shell'
import MobileTopBar from './components/MobileTopBar.vue'

const { t } = useI18n()
const router = useRouter()
const accountStore = useAccountStore()
const credentialStore = useCredentialStore()
const { setPlace } = useMobileShell()
const { themeId, isDark } = useTheme()

const placements = ref<ConversationPlacement[]>([])
const membershipLabel = ref('')
const creditsLabel = ref('')
/** 客户端下载信息：总开关关闭或未配置安装包时整块隐藏（与桌面端共用同一公开接口） */
const downloads = ref<ClientDownloads | null>(null)

const loadDownloads = async () => {
  try {
    const response = await getClientDownloads()
    downloads.value = response.data?.enabled ? response.data : null
  } catch {
    downloads.value = null
  }
}
// App 内手动检查更新（Web/桌面不显示该行）
const isApp = isNativeApp()
const appVersion = ref('')
const checkingUpdate = ref(false)

const loadAppVersion = async () => {
  if (!isApp) return
  appVersion.value = await getCurrentAppVersion()
}

const handleCheckUpdate = async () => {
  if (checkingUpdate.value) return
  checkingUpdate.value = true
  try {
    const decision = await checkAppUpdate()
    if (decision.error) {
      Message.error(t('mobile.update.checkFailed'))
      return
    }
    if (!decision.hasUpdate || !decision.manifest?.url) {
      Message.success(t('mobile.update.upToDate'))
      return
    }
    const manifest = decision.manifest
    const lines = [
      t('mobile.update.version', { from: decision.currentVersion, to: manifest.version }),
    ]
    const size = formatBytes(manifest.size)
    if (size) lines.push(t('mobile.update.size', { size }))
    if (manifest.notes) lines.push('', manifest.notes)
    Modal.confirm({
      title: t('mobile.update.title'),
      content: lines.join('\n'),
      okText: t('mobile.update.download'),
      cancelText: t('mobile.update.later'),
      hideCancel: Boolean(manifest.mandatory),
      onOk: () => void openUpdateUrl(manifest.url),
    })
  } finally {
    checkingUpdate.value = false
  }
}

const loggingOut = ref(false)

const accountInitial = computed(() => (accountStore.account.name || '?').trim().charAt(0))
const themeLabel = computed(() => {
  const option = THEME_OPTIONS.find((item) => item.id === themeId.value)
  if (!option) return ''
  const mode = isDark.value ? t('mobile.mine.themeDark') : t('mobile.mine.themeLight')
  return `${t(option.labelKey)} · ${mode}`
})

const placeLabel = (item: ConversationPlacement) =>
  item.type === 'cloud' ? t('mobile.place.cloud') : item.name || t('mobile.place.unknownDevice')

const loadPlacements = async () => {
  try {
    const resp = await getConversationPlacements()
    placements.value = resp.data || []
  } catch {
    placements.value = []
  }
}

const loadAccountSummary = async () => {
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
}

const ensureAccount = async () => {
  if (accountStore.account.name) return
  try {
    const resp = await getCurrentUser()
    if (resp.data) accountStore.update(resp.data as never)
  } catch {
    /* 拉取失败不阻断页面 */
  }
}

const openPlace = (item: ConversationPlacement) => {
  const scope = item.type === 'cloud' ? 'cloud' : item.device_id || 'cloud'
  setPlace(scope)
  void router.push({ path: '/m/chat', query: { place: scope } })
}

const goSettings = () => {
  void router.push({ path: '/m/settings' })
}

const goDevices = () => {
  void router.push({ path: '/m/devices' })
}

const goReferral = () => {
  void router.push({ path: '/m/referral' })
}

const goMembership = () => {
  void router.push({ path: '/m/membership' })
}

const restartOnboarding = () => {
  void router.push({ path: '/m/onboarding' })
}

const handleLogout = async () => {
  if (loggingOut.value) return
  loggingOut.value = true
  try {
    await logout()
  } catch {
    // 服务端吊销失败不阻塞本地退出：本地凭证必须清掉，避免用户被留在半登录态。
  } finally {
    credentialStore.clear()
    accountStore.clear()
    await router.replace('/auth/login')
    Message.success(t('mobile.mine.logoutSuccess'))
    loggingOut.value = false
  }
}

const confirmLogout = () => {
  Modal.confirm({
    title: t('mobile.mine.logoutConfirmTitle'),
    content: t('mobile.mine.logoutConfirmContent'),
    okText: t('mobile.mine.logoutAction'),
    cancelText: t('mobile.mine.cancel'),
    onOk: () => handleLogout(),
  })
}

onMounted(() => {
  void ensureAccount()
  void loadPlacements()
  void loadAccountSummary()
  void loadDownloads()
  void loadAppVersion()
})
</script>

<style scoped>
.mine-filing {
  margin: 18px 0 8px;
}

.mm-user {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 16px 14px;
  cursor: pointer;
  text-align: left;
  width: 100%;
  font: inherit;
  color: var(--aicss-text);
}
.mm-avatar {
  width: 52px;
  height: 52px;
  border-radius: 50%;
  flex: 0 0 auto;
  background: linear-gradient(
    135deg,
    var(--aicss-accent),
    color-mix(in srgb, var(--aicss-accent) 45%, var(--color-white))
  );
  color: var(--color-white);
  font-size: 19px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
}
.mm-who {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.mm-name {
  font-size: 16px;
  font-weight: 700;
  color: var(--aicss-text);
}
.mm-meta {
  font-size: 10.5px;
  color: var(--aicss-muted);
}
.m2-row__icon.is-brand {
  color: var(--aicss-accent-text);
}
</style>
