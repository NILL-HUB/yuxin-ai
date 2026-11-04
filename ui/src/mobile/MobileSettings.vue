<template>
  <div class="m-page">
    <header class="m-page__head">
      <button type="button" class="m-iconbtn" :aria-label="t('mobile.chat.back')" @click="goBack">
        <icon-left />
      </button>
      <h1 class="m-page__title">{{ t('mobile.settings.title') }}</h1>
      <span class="m-iconbtn" aria-hidden="true" />
    </header>

    <!-- 基本资料 -->
    <div class="m-sectitle">{{ t('mobile.settings.profile') }}</div>
    <div class="m-row">
      <span class="m-row__label">{{ t('mobile.settings.avatar') }}</span>
      <span class="m-row__spacer" />
      <button type="button" class="m-avatar" :disabled="avatarUploading" @click="pickAvatar">
        <img v-if="avatarUrl" :src="avatarUrl" :alt="accountStore.account.name" />
        <span v-else>{{ accountInitial }}</span>
      </button>
      <input ref="avatarInput" type="file" accept="image/*" class="m-hidden" @change="onAvatarPicked" />
    </div>
    <div class="m-row">
      <span class="m-row__label">{{ t('mobile.settings.name') }}</span>
      <input v-model="nameInput" class="m-input" :maxlength="30" :placeholder="t('mobile.settings.namePlaceholder')" />
      <button type="button" class="m-save" :disabled="nameSaving || !nameDirty" @click="saveName">
        {{ nameSaving ? t('mobile.settings.saving') : t('mobile.settings.save') }}
      </button>
    </div>
    <div class="m-row">
      <span class="m-row__label">{{ t('mobile.settings.email') }}</span>
      <span class="m-row__spacer" />
      <span class="m-row__value">{{ accountStore.account.email || '-' }}</span>
    </div>

    <!-- 安全中心 -->
    <div class="m-sectitle">{{ t('mobile.settings.security') }}</div>
    <div class="m-row m-row--stack">
      <input v-model="currentPassword" type="password" class="m-input" :placeholder="t('mobile.settings.currentPassword')" />
      <input v-model="newPassword" type="password" class="m-input" :placeholder="t('mobile.settings.newPassword')" />
      <button type="button" class="m-save" :disabled="passwordSaving || !canSavePassword" @click="savePassword">
        {{ passwordSaving ? t('mobile.settings.saving') : t('mobile.settings.changePassword') }}
      </button>
    </div>

    <!-- 语言 -->
    <div class="m-sectitle">{{ t('mobile.settings.language') }}</div>
    <div class="m-row">
      <button
        v-for="option in localeOptions"
        :key="option.value"
        type="button"
        class="m-chipbtn"
        :class="{ 'is-on': currentLocale === option.value }"
        @click="changeLocale(option.value)"
      >
        {{ option.label }}
      </button>
    </div>

    <!-- 主题与外观 -->
    <div class="m-sectitle">{{ t('mobile.settings.appearance') }}</div>
    <div class="m-theme">
      <ThemePicker />
    </div>

    <!-- 登录设备 -->
    <div class="m-sectitle">{{ t('mobile.settings.devices') }}</div>
    <p v-if="sessionsLoading" class="m-state">{{ t('mobile.common.loading') }}</p>
    <div v-for="session in sessions" :key="session.id" class="m-row m-row--stack-start">
      <div class="m-device__head">
        <span class="m-row__label">{{ session.device_name || t('mobile.settings.unknownDevice') }}</span>
        <span v-if="session.current" class="m-badge-inline">{{ t('mobile.settings.currentDevice') }}</span>
      </div>
      <div class="m-row__value">
        {{ session.location || session.ip || '-' }} ·
        {{ t('mobile.settings.lastActive') }} {{ formatTime(session.last_active_at) }}
      </div>
    </div>
    <p v-if="!sessionsLoading && !sessions.length" class="m-state">
      {{ t('mobile.settings.noDevices') }}
    </p>
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端账号设置（把桌面端设置弹窗的核心能力抠成移动版）。
 *
 * 覆盖：基本资料（头像 / 昵称 / 邮箱只读）、安全中心（改密码）、
 * 语言（中/英，与全站同一套 i18n）、登录设备（当前会话列表）。
 * 服务层与桌面端完全共用（`services/account.ts` 等）；账号绑定（OAuth）
 * 与邮箱换绑暂不在移动端提供，桌面端仍可用。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import { useAccountStore } from '@/shared/stores/account'
import ThemePicker from '@/shared/components/ThemePicker.vue'
import {
  getAccountSessions,
  updateAvatar,
  updateName,
  updatePassword,
} from '@/shared/services/account'
import type { AccountSessionItem } from '@/shared/models/account'
import { useUploadImage } from '@/shared/hooks/use-upload-file'
import { getAppLocale, setAppLocale } from '@/shared/i18n'
import type { AppLocale } from '@/shared/i18n'
import { getUserAvatarUrl } from '@/shared/utils/helper'
import { getErrorMessage } from '@/shared/utils/error'
import { isPasswordValid } from '@/shared/utils/password-policy'

const { t, locale } = useI18n()
const router = useRouter()
const accountStore = useAccountStore()

const { image_url: uploadedAvatar, handleUploadImage } = useUploadImage()
const avatarInput = ref<HTMLInputElement | null>(null)
const avatarUploading = ref(false)
const avatarOverride = ref('')
const nameInput = ref(accountStore.account.name || '')
const nameSaving = ref(false)
const currentPassword = ref('')
const newPassword = ref('')
const passwordSaving = ref(false)
const sessions = ref<AccountSessionItem[]>([])
const sessionsLoading = ref(false)

const accountInitial = computed(() => (accountStore.account.name || '?').trim().charAt(0))
const avatarUrl = computed(
  () => avatarOverride.value || getUserAvatarUrl(accountStore.account.avatar, accountStore.account.name),
)
const nameDirty = computed(() => nameInput.value.trim() !== (accountStore.account.name || '').trim())
const canSavePassword = computed(
  () => currentPassword.value.length > 0 && isPasswordValid(newPassword.value),
)
const currentLocale = computed(() => getAppLocale() as AppLocale)
const localeOptions: Array<{ value: AppLocale; label: string }> = [
  { value: 'zh-CN', label: '中文' },
  { value: 'en-US', label: 'English' },
]

const goBack = () => router.back()

/* ---------------- 基本资料 ---------------- */

const pickAvatar = () => avatarInput.value?.click()

const onAvatarPicked = async (event: Event) => {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  avatarUploading.value = true
  try {
    await handleUploadImage(file)
    if (uploadedAvatar.value) {
      await updateAvatar(uploadedAvatar.value)
      avatarOverride.value = uploadedAvatar.value
      accountStore.update({ avatar: uploadedAvatar.value })
      Message.success(t('mobile.settings.avatarUpdated'))
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.settings.saveFailed')))
  } finally {
    avatarUploading.value = false
  }
}

const saveName = async () => {
  const name = nameInput.value.trim()
  if (!name || !nameDirty.value) return
  nameSaving.value = true
  try {
    await updateName(name)
    accountStore.update({ name })
    Message.success(t('mobile.settings.nameUpdated'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.settings.saveFailed')))
  } finally {
    nameSaving.value = false
  }
}

/* ---------------- 安全中心 ---------------- */

const savePassword = async () => {
  if (!canSavePassword.value) return
  passwordSaving.value = true
  try {
    await updatePassword(currentPassword.value, newPassword.value)
    currentPassword.value = ''
    newPassword.value = ''
    Message.success(t('mobile.settings.passwordUpdated'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.settings.saveFailed')))
  } finally {
    passwordSaving.value = false
  }
}

/* ---------------- 语言 ---------------- */

const changeLocale = (value: AppLocale) => {
  if (value === currentLocale.value) return
  setAppLocale(value)
  locale.value = value
}

/* ---------------- 登录设备 ---------------- */

const formatTime = (ts: number) => {
  if (!ts) return '-'
  const date = new Date(ts * 1000)
  return `${date.getMonth() + 1}-${String(date.getDate()).padStart(2, '0')} ${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

const loadSessions = async () => {
  sessionsLoading.value = true
  try {
    const resp = await getAccountSessions()
    sessions.value = resp.data?.sessions || []
  } catch {
    sessions.value = []
  } finally {
    sessionsLoading.value = false
  }
}

onMounted(loadSessions)
</script>

<style scoped>
.m-theme { padding: 0 16px 4px; }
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
.m-page__title { flex: 1; min-width: 0; font-size: 16px; font-weight: 500; margin: 0; text-align: center; }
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

.m-sectitle {
  font-size: 12px;
  color: var(--aicss-subtle);
  padding: 14px 16px 6px;
}

.m-row {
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
}
.m-row--stack { flex-direction: column; align-items: stretch; }
.m-row--stack-start { flex-direction: column; align-items: stretch; gap: 4px; }
.m-row__label { flex: 0 0 auto; color: var(--aicss-text); }
.m-row__spacer { flex: 1; }
.m-row__value { font-size: 12.5px; color: var(--aicss-muted); text-align: right; }
.m-device__head { display: flex; align-items: center; gap: 8px; }

.m-input {
  appearance: none;
  font: inherit;
  font-size: 14px;
  flex: 1;
  min-width: 0;
  padding: 8px 10px;
  border: 1px solid var(--aicss-border-strong);
  border-radius: 10px;
  background: var(--aicss-bg);
  color: var(--aicss-text);
}
.m-input::placeholder { color: var(--aicss-subtle); }

.m-save {
  appearance: none;
  font: inherit;
  font-size: 12.5px;
  padding: 7px 14px;
  border: 0;
  border-radius: 999px;
  background: var(--aicss-accent);
  color: #fff;
  cursor: pointer;
  flex: 0 0 auto;
}
.m-save:disabled { opacity: 0.45; cursor: not-allowed; }

.m-avatar {
  appearance: none;
  width: 40px;
  height: 40px;
  border-radius: 999px;
  padding: 0;
  border: 1px solid var(--aicss-border-strong);
  background: linear-gradient(135deg, var(--aicss-accent), var(--aicss-violet));
  color: #fff;
  font-weight: 500;
  cursor: pointer;
  overflow: hidden;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.m-avatar img { width: 100%; height: 100%; object-fit: cover; }
.m-hidden { display: none; }

.m-chipbtn {
  appearance: none;
  font: inherit;
  font-size: 13px;
  padding: 7px 16px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border-strong);
  background: var(--aicss-bg);
  color: var(--aicss-text-2);
  cursor: pointer;
}
.m-chipbtn.is-on { background: var(--aicss-accent); border-color: var(--aicss-accent); color: #fff; }

.m-badge-inline {
  font-size: 11px;
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
}

.m-state { padding: 12px 16px; color: var(--aicss-muted); font-size: 12.5px; }
</style>
