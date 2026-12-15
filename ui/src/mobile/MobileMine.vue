<template>
  <div class="m2-page">
    <IosNavBar :title="t('mobile.mine.title')" back-to="/m/home" />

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

      <IosList :header="t('mobile.mine.sessionsSection')" :footer="t('mobile.mine.sessionsRule')">
        <IosListRow
          v-for="item in placements"
          :key="item.device_id || 'cloud'"
          clickable
          :label="placeLabel(item)"
          :value="t('mobile.mine.sessionCount', { count: item.count })"
          chevron
          @click="openPlace(item)"
        >
          <template #icon>
            <component
              :is="item.type === 'cloud' ? 'icon-message' : 'icon-computer'"
              class="ios-row__icon"
            />
          </template>
        </IosListRow>
        <IosListRow v-if="!placements.length" label="" description="">
          <template #icon><icon-message class="ios-row__icon" /></template>
          <span class="ios-row__desc">{{ t('mobile.mine.sessionsEmpty') }}</span>
        </IosListRow>
      </IosList>

      <!-- 设置：设备 / 外观 / 新手引导 -->
      <IosList :header="t('mobile.mine.settingsSection')">
        <IosListRow clickable :label="t('mobile.mine.deviceManage')" chevron @click="goDevices">
          <template #icon><icon-computer class="ios-row__icon" /></template>
        </IosListRow>
        <IosListRow
          clickable
          :label="t('mobile.mine.appearance')"
          :value="themeLabel"
          chevron
          @click="goSettings"
        >
          <template #icon><icon-sun class="ios-row__icon" /></template>
        </IosListRow>
        <IosListRow
          v-if="isApp"
          data-test="mobile-check-update"
          clickable
          :label="t('mobile.mine.checkUpdate')"
          :value="appVersion ? `v${appVersion}` : ''"
          chevron
          @click="handleCheckUpdate"
        >
          <template #icon><icon-refresh class="ios-row__icon" /></template>
        </IosListRow>
        <IosListRow
          clickable
          :label="t('mobile.mine.replayOnboarding')"
          chevron
          @click="restartOnboarding"
        >
          <template #icon><icon-question-circle class="ios-row__icon" /></template>
        </IosListRow>
      </IosList>

      <!-- 服务：知识库 / 会员中心 / 分享赚钱 -->
      <IosList :header="t('mobile.mine.servicesSection')">
        <IosListRow clickable :label="t('mobile.mine.knowledge')" chevron @click="goKnowledge">
          <template #icon><icon-book class="ios-row__icon" /></template>
        </IosListRow>
        <IosListRow
          clickable
          :label="t('mobile.mine.membershipCenter')"
          chevron
          @click="goMembership"
        >
          <template #icon><icon-star class="ios-row__icon" /></template>
        </IosListRow>
        <IosListRow clickable :label="t('mobile.mine.referral')" chevron @click="goReferral">
          <template #icon><icon-share-alt class="ios-row__icon" /></template>
        </IosListRow>
      </IosList>

      <button
        type="button"
        class="ios-btn ios-btn--destructive ios-btn--block"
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
import {
  buildAppUpdateContent,
  checkAppUpdate,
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
import { IosList, IosListRow, IosNavBar } from './components/ios'

const { t } = useI18n()
const router = useRouter()
const accountStore = useAccountStore()
const credentialStore = useCredentialStore()
const { setPlace } = useMobileShell()
const { themeId, isDark } = useTheme()

const placements = ref<ConversationPlacement[]>([])
const membershipLabel = ref('')
const creditsLabel = ref('')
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
    Modal.confirm({
      title: t('mobile.update.title'),
      content: buildAppUpdateContent(decision, manifest, {
        version: (to, from) => t('mobile.update.version', { from, to }),
        size: (size) => t('mobile.update.size', { size }),
        unknownVersion: t('mobile.update.unknownVersion'),
      }),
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

const goKnowledge = () => {
  void router.push({ path: '/m/knowledge' })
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
