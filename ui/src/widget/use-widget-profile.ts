import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { getCurrentUser } from '@/shared/services/account'
import { getMembershipSummary } from '@/shared/services/billing'
import { useAccountStore } from '@/shared/stores/account'
import { getUserAvatarUrl } from '@/shared/utils/helper'

/**
 * 组件账号卡（收起态悬停头像）：
 * 用户名 / 头像走账号 store，会员与算力余额走会员摘要（single source：`/membership/summary`）。
 * 悬停触发刷新并按 PROFILE_REFRESH_MS 节流；摘要失败保留上次数值，不用 0 冒充余额。
 */
export const PROFILE_REFRESH_MS = 30_000

export const useWidgetProfile = (isLoggedIn: () => boolean) => {
  const { t } = useI18n()
  const accountStore = useAccountStore()

  const membershipName = ref('')
  const membershipActive = ref(false)
  const creditBalance = ref<number | null>(null)
  let fetchedAt = 0

  const displayName = computed(() => accountStore.account.name || t('widget.profile.guest'))
  const avatarUrl = computed(() =>
    getUserAvatarUrl(accountStore.account.avatar, accountStore.account.name),
  )
  const avatarText = computed(() => (accountStore.account.name || '钰').trim().charAt(0) || '钰')
  const membershipLabel = computed(() =>
    membershipActive.value && membershipName.value
      ? membershipName.value
      : t('widget.profile.freeUser'),
  )
  const creditsValue = computed(() =>
    creditBalance.value === null ? '—' : creditBalance.value.toLocaleString(),
  )

  const loadProfile = async (force = false) => {
    if (!isLoggedIn()) return
    const now = Date.now()
    if (!force && now - fetchedAt < PROFILE_REFRESH_MS) return
    fetchedAt = now
    try {
      if (!accountStore.account.name) {
        const resp = await getCurrentUser()
        if (resp.data) accountStore.update(resp.data as never)
      }
    } catch {
      /* 资料拉取失败不阻断账号卡：沿用本地缓存 */
    }
    try {
      const summary = await getMembershipSummary()
      const membership = summary?.membership
      membershipActive.value = Boolean(membership?.is_active && membership?.plan?.name)
      membershipName.value = membership?.plan?.name || ''
      creditBalance.value = Number(summary?.credit_account?.balance ?? 0)
    } catch {
      /* 摘要拉取失败：保留上次数值 */
    }
  }

  /** 退出登录时清空：避免换号后仍显示上一个账号的会员/算力。 */
  const reset = () => {
    membershipName.value = ''
    membershipActive.value = false
    creditBalance.value = null
    fetchedAt = 0
  }

  return {
    displayName,
    avatarUrl,
    avatarText,
    membershipLabel,
    creditsValue,
    loadProfile,
    reset,
  }
}
