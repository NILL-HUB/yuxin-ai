<template>
  <div class="m-page">
    <header class="m-page__head">
      <button
        v-if="nav === 'drawer'"
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.shell.openNav')"
        @click="openDrawer?.()"
      >
        <icon-menu />
      </button>
      <h1 class="m-page__title">{{ t('mobile.mine.title') }}</h1>
      <span class="m-iconbtn" aria-hidden="true" />
    </header>

    <!-- 用户卡：会员标识 + 剩余算力；点击进入账号设置 -->
    <button type="button" class="m-user" @click="goSettings">
      <span class="m-user__avatar">{{ accountInitial }}</span>
      <span class="m-user__who">
        <span class="m-user__name">{{ accountStore.account.name || '-' }}</span>
        <span class="m-user__meta">
          <span class="m-user__member">{{ membershipLabel }}</span>
          <span v-if="creditsLabel" class="m-user__credits">{{ creditsLabel }}</span>
        </span>
      </span>
      <icon-right class="m-user__chev" />
    </button>

    <!-- 会话板块：云端置顶 + 有会话的设备；只列产生过会话的位置 -->
    <div class="m-sectitle">{{ t('mobile.mine.sessionsSection') }}</div>

    <template v-if="placements.length">
      <button
        v-for="item in placements"
        :key="item.device_id || 'cloud'"
        type="button"
        class="m-row m-row--clickable"
        @click="openPlace(item)"
      >
        <component
          :is="item.type === 'cloud' ? 'icon-message' : 'icon-computer'"
          class="m-row__icon"
          :class="{ 'is-brand': item.type === 'cloud' }"
        />
        <span class="m-row__label">{{ placeLabel(item) }}</span>
        <span class="m-row__value">
          {{ t('mobile.mine.sessionCount', { count: item.count }) }}
        </span>
        <icon-right class="m-row__chev" />
      </button>
      <p class="m-note">{{ t('mobile.mine.sessionsRule') }}</p>
    </template>

    <div v-else class="m-emptycard">
      <icon-message class="m-emptycard__icon" />
      <p class="m-emptycard__title">{{ t('mobile.mine.sessionsEmpty') }}</p>
      <p class="m-emptycard__hint">{{ t('mobile.mine.sessionsEmptyHint') }}</p>
    </div>

    <!-- 整理：会话管理（按位置聚合 → 组内按时间） -->
    <div class="m-sectitle">{{ t('mobile.mine.manageSection') }}</div>
    <button type="button" class="m-row m-row--clickable" @click="goSessionManage">
      <icon-message class="m-row__icon" />
      <span class="m-row__label">{{ t('mobile.mine.sessionManage') }}</span>
      <span v-if="totalConversations" class="m-row__value">
        {{ t('mobile.mine.sessionCount', { count: totalConversations }) }}
      </span>
      <icon-right class="m-row__chev" />
    </button>

    <!-- 偏好 -->
    <div class="m-sectitle">{{ t('mobile.mine.prefSection') }}</div>
    <button type="button" class="m-row m-row--clickable" @click="toggleTheme">
      <icon-sun class="m-row__icon" />
      <span class="m-row__label">{{ t('mobile.mine.theme') }}</span>
      <span class="m-row__value">{{ isDark ? t('mobile.mine.themeDark') : t('mobile.mine.themeLight') }}</span>
      <icon-right class="m-row__chev" />
    </button>
    <button type="button" class="m-row m-row--clickable" @click="toggleNav">
      <icon-menu class="m-row__icon" />
      <span class="m-row__label">{{ t('mobile.mine.navShape') }}</span>
      <span class="m-row__value">
        {{ nav === 'tabs' ? t('mobile.mine.navTabs') : t('mobile.mine.navDrawer') }}
      </span>
      <icon-right class="m-row__chev" />
    </button>
    <button type="button" class="m-row m-row--clickable" @click="goDevices">
      <icon-computer class="m-row__icon" />
      <span class="m-row__label">{{ t('mobile.mine.devices') }}</span>
      <icon-right class="m-row__chev" />
    </button>

    <button type="button" class="m-cta" @click="restartOnboarding">
      {{ t('mobile.mine.replayOnboarding') }}
    </button>

    <button type="button" class="m-cta m-cta--danger" :disabled="loggingOut" @click="confirmLogout">
      {{ t('mobile.mine.logout') }}
    </button>
  </div>
</template>

<script setup lang="ts">
/**
 * 「我的」页：用户卡 + **会话板块**（按执行位置分区的入口）+ 偏好。
 *
 * 会话板块规则（与产品确认一致）：只有产生过会话的位置才出现（自动绑定但
 * 没用过的设备不出现）；清空某位置全部会话后自动消失；云端默认置顶。
 * 点某一行 = 切换当前位置并进入该位置的会话列表。
 */
import { computed, inject, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message, Modal } from '@arco-design/web-vue'
import { useAccountStore } from '@/shared/stores/account'
import { getConversationPlacements } from '@/shared/services/conversation'
import { getCurrentUser } from '@/shared/services/account'
import { getMembershipSummary } from '@/shared/services/billing'
import { logout } from '@/shared/services/auth'
import { useCredentialStore } from '@/shared/stores/credential'
import type { ConversationPlacement } from '@/shared/services/conversation'
import { useTheme } from '@/shared/theme'
import { MOBILE_SHELL_CONTEXT, useMobileShell } from './use-mobile-shell'

const { t } = useI18n()
const router = useRouter()
const accountStore = useAccountStore()
const credentialStore = useCredentialStore()
const context = inject(MOBILE_SHELL_CONTEXT, null)
const openDrawer = context?.openDrawer
const { nav, setNav, setPlace } = useMobileShell()
const { isDark, toggleTheme } = useTheme()

const placements = ref<ConversationPlacement[]>([])
const membershipLabel = ref('')
const creditsLabel = ref('')

const accountInitial = computed(() => (accountStore.account.name || '?').trim().charAt(0))

/** 位置展示名：云端固定；设备取注册名，设备已移除时兜底「未知设备」。 */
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

/** 会员标识与剩余算力（与桌面端同源：服务端生效判定 + 算力账户余额）。 */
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

const totalConversations = computed(() =>
  placements.value.reduce((sum, item) => sum + (item.count || 0), 0),
)

const goSessionManage = () => {
  void router.push({ path: '/m/sessions/manage' })
}

const goSettings = () => {
  void router.push({ path: '/m/settings' })
}

/** 账号资料兜底加载：凭证被重建（如重新登录）后本地资料可能为空。 */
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
  // 进入该位置的会话列表（对话页按 place 筛选；全部=不带参数）
  void router.push({ path: '/m/chat', query: { place: scope } })
}

const toggleNav = () => {
  setNav(nav.value === 'tabs' ? 'drawer' : 'tabs')
}

const goDevices = () => {
  void router.push({ path: '/m/devices' })
}

const restartOnboarding = () => {
  void router.push({ path: '/m/onboarding' })
}

const loggingOut = ref(false)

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
})
</script>

<style scoped>
.m-page {
  min-height: 100%;
  display: flex;
  flex-direction: column;
  padding-bottom: 20px;
}
.m-page__head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px 6px;
}
.m-page__title {
  flex: 1;
  min-width: 0;
  font-size: 16px;
  font-weight: 500;
  margin: 0;
  padding-left: 2px;
}
.m-iconbtn {
  appearance: none;
  border: 1px solid transparent;
  background: transparent;
  color: var(--aicss-text-2);
  width: 34px;
  height: 34px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex: 0 0 auto;
}
.m-iconbtn:hover { background: var(--aicss-surface-2); }

.m-user {
  appearance: none;
  font: inherit;
  text-align: left;
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 2px 12px 8px;
  padding: 12px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  border-radius: var(--aicss-radius);
  width: calc(100% - 24px);
  color: var(--aicss-text-2);
}
.m-user__avatar {
  width: 38px;
  height: 38px;
  border-radius: 999px;
  background: linear-gradient(135deg, var(--aicss-accent), var(--aicss-violet));
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-weight: 500;
  flex: 0 0 auto;
}
.m-user__who { min-width: 0; }
.m-user__name { font-weight: 500; }
.m-user__meta { display: flex; align-items: center; gap: 6px; margin-top: 3px; flex-wrap: wrap; }
.m-user__member {
  font-size: 11px;
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
}
.m-user__credits { font-size: 11.5px; color: var(--aicss-muted); }
.m-user__chev { color: var(--aicss-subtle); flex: 0 0 auto; margin-left: auto; }

.m-sectitle {
  font-size: 12px;
  color: var(--aicss-subtle);
  padding: 12px 16px 6px;
}

.m-row {
  appearance: none;
  font: inherit;
  text-align: left;
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0 12px 8px;
  padding: 11px 12px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  border-radius: var(--aicss-radius);
  color: var(--aicss-text-2);
  font-size: 14px;
  width: calc(100% - 24px);
}
.m-row--clickable { cursor: pointer; }
.m-row__icon { font-size: 17px; color: var(--aicss-muted); flex: 0 0 auto; }
.m-row__icon.is-brand { color: var(--aicss-accent-text); }
.m-row__label { flex: 1; min-width: 0; color: var(--aicss-text); }
.m-row__value { font-size: 12px; color: var(--aicss-muted); flex: 0 0 auto; }
.m-row__chev { color: var(--aicss-subtle); flex: 0 0 auto; }

.m-note {
  font-size: 11.5px;
  color: var(--aicss-muted);
  margin: 0 16px 6px;
  line-height: 1.5;
}

.m-emptycard {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  margin: 0 12px;
  padding: 20px 16px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  border-radius: var(--aicss-radius);
  text-align: center;
}
.m-emptycard__icon { font-size: 26px; color: var(--aicss-subtle); }
.m-emptycard__title { color: var(--aicss-text); margin: 4px 0 0; font-size: 13.5px; }
.m-emptycard__hint { font-size: 11.5px; color: var(--aicss-muted); margin: 0; line-height: 1.6; }

.m-cta {
  appearance: none;
  font: inherit;
  align-self: center;
  margin: 16px 12px 0;
  padding: 9px 18px;
  border: 1px dashed var(--aicss-border-strong);
  border-radius: 999px;
  background: transparent;
  color: var(--aicss-muted);
  cursor: pointer;
  font-size: 12.5px;
}

.m-cta--danger {
  color: var(--aicss-danger);
  border-color: color-mix(in srgb, var(--aicss-danger) 35%, transparent);
}
</style>
