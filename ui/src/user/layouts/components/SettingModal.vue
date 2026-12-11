<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { useAccountStore } from '@/shared/stores/account'
import {
  useGetAccountLoginHistory,
  useGetAccountSessions,
  useGetCurrentUser,
  useRevokeAccountSession,
  useRevokeOtherAccountSessions,
  useSendChangeEmailCode,
  useUnbindOAuth,
  useUpdateAvatar,
  useUpdateEmail,
  useUpdateName,
  useUpdatePassword,
  useSendBindPhoneCode,
  useBindPhone,
  useUnbindPhone,
  useSendVerifyEmailCode,
  useVerifyEmail,
} from '@/shared/hooks/use-account'
import { useUploadImage } from '@/shared/hooks/use-upload-file'
import { useProvider } from '@/shared/hooks/use-oauth'
import { DEFAULT_AVATAR_URL } from '@/shared/utils/constants'
import { formatTimestampLong } from '@/shared/utils/time-formatter'
import { copyTextToClipboard } from '@/shared/utils/clipboard'
import { type AccountLoginHistoryItem, type AccountSessionItem } from '@/shared/models/account'
import { getErrorMessage } from '@/shared/utils/error'
import { isPasswordValid } from '@/shared/utils/password-policy'
import {
  buildSessionDeviceItems,
  buildSessionMetaItems,
} from '@/user/layouts/components/setting-session-display'
import { DEFAULT_LOCALE, type AppLocale, isSupportedLocale, setAppLocale } from '@/shared/i18n'
import { getAiWatermark, updateAiWatermark, updateUserNo } from '@/shared/services/account'
import AppPagination from '@/shared/components/AppPagination.vue'
import ThemePicker from '@/shared/components/ThemePicker.vue'
import DeviceListPanel from '@/user/components/DeviceListPanel.vue'
import WebPushToggle from '@/shared/components/WebPushToggle.vue'
import type { DesktopDeviceItem } from '@/shared/services/desktop-device'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import {
  changePrivacyPin,
  disablePrivacyPin,
  getPrivacyStatus,
  resetPrivacyPin,
  sendPrivacyResetCode,
  setupPrivacyPin,
} from '@/shared/services/privacy'
import type { PrivacyStatus } from '@/shared/models/privacy'
import DesktopClientPanel from '@/user/components/DesktopClientPanel.vue'
import { getDesktopAppModeBridge } from '@/shared/utils/desktop-app-mode'

/** 桌面客户端专属设置（开机自启/唤醒词/更新/诊断）：Web 端不显示该页签 */
const isDesktopClient = Boolean(getDesktopAppModeBridge())

type SettingsTabKey =
  | 'profile'
  | 'security'
  | 'bindings'
  | 'devices'
  | 'myDevices'
  | 'desktop'
  | 'language'
  | 'appearance'
  | 'privacy'

const DEFAULT_AVATAR = DEFAULT_AVATAR_URL
const OAUTH_ACTION_STORAGE_KEY = 'account_oauth_action'
const providerLabels: Record<string, string> = {
  github: 'GitHub',
  google: 'Google',
}

const props = withDefaults(
  defineProps<{
    visible: boolean
    initialTab?: string
  }>(),
  {
    initialTab: 'profile',
  },
)

const emits = defineEmits<{
  (event: 'update:visible', value: boolean): void
}>()

const router = useRouter()

/** 从「我的设备」选择设备：先写路由再关闭设置，避免关闭时的 query 清理覆盖 device_id。 */
const handleUseDeviceFromSettings = async (device: DesktopDeviceItem) => {
  await router.push({ path: '/home', query: { device_id: device.device_id } })
  emits('update:visible', false)
}

const { t, locale } = useI18n()
const accountStore = useAccountStore()
const { current_user, loadCurrentUser } = useGetCurrentUser()
const {
  loading: loginHistoryLoading,
  history_state,
  loadAccountLoginHistory,
} = useGetAccountLoginHistory()
const { loading: sessionsLoading, session_state, loadAccountSessions } = useGetAccountSessions()
const { handleUpdateAvatar } = useUpdateAvatar()
const { handleUpdateName } = useUpdateName()
const { handleUpdatePassword } = useUpdatePassword()
const { loading: sendEmailCodeLoading, handleSendChangeEmailCode } = useSendChangeEmailCode()
const { loading: updateEmailLoading, handleUpdateEmail } = useUpdateEmail()
const { handleUnbindOAuth } = useUnbindOAuth()
const { loading: sendBindPhoneCodeLoading, handleSendBindPhoneCode: requestSendBindPhoneCode } =
  useSendBindPhoneCode()
const { loading: bindPhoneLoading, handleBindPhone } = useBindPhone()
const { loading: unbindPhoneLoading, handleUnbindPhone } = useUnbindPhone()
const {
  loading: sendVerifyEmailCodeLoading,
  handleSendVerifyEmailCode: requestSendVerifyEmailCode,
} = useSendVerifyEmailCode()
const { loading: verifyEmailLoading, handleVerifyEmail } = useVerifyEmail()
const { loading: revokeOthersLoading, handleRevokeOtherAccountSessions } =
  useRevokeOtherAccountSessions()
const { handleRevokeAccountSession } = useRevokeAccountSession()
const { image_url, handleUploadImage } = useUploadImage()
const { redirect_url, handleProvider } = useProvider()

const updateName = ref(false)
const updateEmailMode = ref(false)
const verifyEmailMode = ref(false)
const phoneBindMode = ref(false)
const phoneUnbindMode = ref(false)
const selectedTab = ref<SettingsTabKey>('profile')
// ============ 生成内容 AI 水印（默认关闭） ============
// 生成的海报/图片是用户直接拿去用的商业素材，默认不带「AI生成」角标；
// 需要合规声明时在这里主动打开（跨设备跟随，落 account_setting.ai_watermark）。
const aiWatermark = ref(false)
const aiWatermarkLoading = ref(false)
const aiWatermarkSaving = ref(false)

const loadAiWatermark = async () => {
  if (aiWatermarkLoading.value) return
  aiWatermarkLoading.value = true
  try {
    const resp = await getAiWatermark()
    aiWatermark.value = resp.data?.enabled === true
  } catch {
    // 读取失败保持默认关闭（与服务端缺省一致），不打扰用户
    aiWatermark.value = false
  } finally {
    aiWatermarkLoading.value = false
  }
}

const toggleAiWatermark = async (value: boolean) => {
  if (aiWatermarkSaving.value) return
  const previous = aiWatermark.value
  aiWatermark.value = value
  aiWatermarkSaving.value = true
  try {
    const resp = await updateAiWatermark(value)
    aiWatermark.value = resp.data?.enabled === true
    Message.success(t('settings.appearance.watermarkSaved'))
  } catch (error) {
    aiWatermark.value = previous
    Message.error(getErrorMessage(error))
  } finally {
    aiWatermarkSaving.value = false
  }
}
// ============ 隐私密码 ============
const privacyStatus = ref<PrivacyStatus | null>(null)
const privacyLoading = ref(false)
const privacySaving = ref(false)
const privacyForm = ref({
  pin: '',
  confirm_pin: '',
  current_pin: '',
  new_pin: '',
  code: '',
})
const resetCodeSent = ref(false)
// 隐私密码找回唯一通道是绑定邮箱；未绑定时提前说明并引导，避免点了没反应。
const hasBoundEmail = computed(() => Boolean(String(accountStore.account.email || '').trim()))

const loadPrivacyStatus = async () => {
  privacyLoading.value = true
  try {
    privacyStatus.value = await getPrivacyStatus()
  } catch {
    privacyStatus.value = null
  } finally {
    privacyLoading.value = false
  }
}

const validSixDigitPin = (pin: string) => /^\d{6}$/.test(pin.trim())

const handleSetupPrivacy = async () => {
  const form = privacyForm.value
  if (!validSixDigitPin(form.pin)) {
    Message.warning(t('settings.privacy.pinInvalid'))
    return
  }
  if (form.pin !== form.confirm_pin) {
    Message.warning(t('settings.privacy.pinMismatch'))
    return
  }
  privacySaving.value = true
  try {
    privacyStatus.value = await setupPrivacyPin(form.pin, form.current_pin)
    privacyForm.value = { pin: '', confirm_pin: '', current_pin: '', new_pin: '', code: '' }
    Message.success(t('settings.privacy.setupSuccess'))
  } finally {
    privacySaving.value = false
  }
}

const handleChangePrivacy = async () => {
  const form = privacyForm.value
  if (!validSixDigitPin(form.current_pin) || !validSixDigitPin(form.new_pin)) {
    Message.warning(t('settings.privacy.pinInvalid'))
    return
  }
  if (form.new_pin !== form.confirm_pin) {
    Message.warning(t('settings.privacy.pinMismatch'))
    return
  }
  privacySaving.value = true
  try {
    privacyStatus.value = await changePrivacyPin(form.current_pin, form.new_pin)
    privacyForm.value = { pin: '', confirm_pin: '', current_pin: '', new_pin: '', code: '' }
    Message.success(t('settings.privacy.changeSuccess'))
  } finally {
    privacySaving.value = false
  }
}

const handleDisablePrivacy = async () => {
  const pin = privacyForm.value.current_pin
  if (!validSixDigitPin(pin)) {
    Message.warning(t('settings.privacy.pinInvalid'))
    return
  }
  privacySaving.value = true
  try {
    privacyStatus.value = await disablePrivacyPin(pin)
    privacyForm.value = { pin: '', confirm_pin: '', current_pin: '', new_pin: '', code: '' }
    Message.success(t('settings.privacy.disableSuccess'))
  } finally {
    privacySaving.value = false
  }
}

const handleSendResetCode = async () => {
  privacySaving.value = true
  try {
    await sendPrivacyResetCode()
    resetCodeSent.value = true
    Message.success(t('settings.privacy.resetCodeSent'))
  } catch (error) {
    // 例如账号未绑定邮箱：必须让用户看到原因，不能静默失败。
    Message.error(getErrorMessage(error, t('settings.privacy.resetFailed')))
  } finally {
    privacySaving.value = false
  }
}

const handleResetPrivacy = async () => {
  const form = privacyForm.value
  if (!form.code.trim() || !validSixDigitPin(form.new_pin)) {
    Message.warning(t('settings.privacy.pinInvalid'))
    return
  }
  if (form.new_pin !== form.confirm_pin) {
    Message.warning(t('settings.privacy.pinMismatch'))
    return
  }
  privacySaving.value = true
  try {
    privacyStatus.value = await resetPrivacyPin(form.code.trim(), form.new_pin)
    privacyForm.value = { pin: '', confirm_pin: '', current_pin: '', new_pin: '', code: '' }
    resetCodeSent.value = false
    Message.success(t('settings.privacy.resetSuccess'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('settings.privacy.resetFailed')))
  } finally {
    privacySaving.value = false
  }
}
const bindingLoadingProvider = ref('')
const unbindLoadingProvider = ref('')
const revokingSessionId = ref('')
const emailCodeCountdown = ref(0)
const emailCodeTimer = ref<number>()
const devicePanelError = ref('')
const historyFilters = ref({
  status: 'all',
  search: '',
  current_page: 1,
  page_size: 5,
})

// 移动端响应式：<=768px 时弹窗占满屏宽，左侧 Tab 栏改为顶部横向滚动
const isMobile = ref(false)
const updateIsMobile = () => {
  isMobile.value = window.innerWidth <= 768
}
onMounted(() => {
  updateIsMobile()
  window.addEventListener('resize', updateIsMobile)
  // 水印开关是账号级设置：打开弹窗就同步一次，避免显示陈旧值
  void loadAiWatermark()
})
onBeforeUnmount(() => {
  window.removeEventListener('resize', updateIsMobile)
})

const normalizeTab = (tab?: string): SettingsTabKey => {
  if (
    tab === 'security' ||
    tab === 'bindings' ||
    tab === 'devices' ||
    tab === 'myDevices' ||
    tab === 'desktop' ||
    tab === 'language' ||
    tab === 'appearance' ||
    tab === 'privacy'
  ) {
    return tab
  }
  return 'profile'
}

const resolveAvatar = (avatar?: string) => avatar || DEFAULT_AVATAR

const createAccountForm = () => {
  const avatar = resolveAvatar(accountStore.account.avatar)

  return {
    fileList: [{ uid: '1', name: 'avatar', url: avatar }],
    name: accountStore.account.name,
    avatar,
  }
}

const createSecurityForm = () => ({
  current_password: '',
  new_password: '',
  confirm_password: '',
})

const createEmailForm = () => ({
  email: accountStore.account.email,
  code: '',
  current_password: '',
})

const createVerifyEmailForm = () => ({
  code: '',
})

const createPhoneForm = () => ({
  phone: '',
  code: '',
})

const accountForm = ref(createAccountForm())
const securityForm = ref(createSecurityForm())
const emailForm = ref(createEmailForm())
const verifyEmailForm = ref(createVerifyEmailForm())
const phoneForm = ref(createPhoneForm())

const historyStatusOptions = computed(() => [
  { label: t('settings.history.statusAll'), value: 'all' },
  { label: t('common.status.active'), value: 'active' },
  { label: t('common.status.revoked'), value: 'revoked' },
  { label: t('common.status.expired'), value: 'expired' },
  { label: t('common.status.legacy'), value: 'legacy' },
])

const currentLocale = computed<AppLocale>(() => {
  return isSupportedLocale(locale.value) ? locale.value : DEFAULT_LOCALE
})

const languageOptions = computed(() => [
  {
    value: 'zh-CN' as AppLocale,
    label: t('settings.language.options.zhCN'),
    code: 'zh-CN',
    isDefault: true,
  },
  {
    value: 'en-US' as AppLocale,
    label: t('settings.language.options.enUS'),
    code: 'en-US',
    isDefault: false,
  },
])

const oauthBindings = computed(() => accountStore.account.oauth_bindings ?? [])
const boundProviderCount = computed(
  () => oauthBindings.value.filter((item: { bound: boolean }) => item.bound).length,
)
const needsPasswordSetup = computed(() => !accountStore.account.password_set)
const canUnbindWithoutLockout = computed(
  () => accountStore.account.password_set || boundProviderCount.value > 1,
)
const accountSessions = computed<AccountSessionItem[]>(
  () => (session_state.value.sessions ?? []) as AccountSessionItem[],
)
const loginHistory = computed<AccountLoginHistoryItem[]>(
  () => (history_state.value.history ?? []) as AccountLoginHistoryItem[],
)
const sessionCapable = computed(() => Boolean(session_state.value.session_capable))
const otherSessions = computed(() => accountSessions.value.filter((item) => !item.current))
const currentLegacySession = computed(() =>
  accountSessions.value.find((item) => item.current && item.legacy),
)
const devicePanelLoading = computed(() => sessionsLoading.value || loginHistoryLoading.value)
const latestUnusualLogin = computed<AccountLoginHistoryItem | null>(() => {
  const latestItem = loginHistory.value[0]
  return latestItem?.unusual_ip ? latestItem : null
})
const emailCodeButtonText = computed(() =>
  emailCodeCountdown.value > 0
    ? t('common.actions.resendInSeconds', { count: emailCodeCountdown.value })
    : t('common.actions.sendCode'),
)

const validateEmail = (email: string) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)

const validatePhone = (phone: string) => /^1[3-9]\d{9}$/.test(phone)

const formatIpLocation = (ip?: string, location?: string, emptyText?: string) => {
  const normalizedIp = (ip || '').trim()
  const normalizedLocation = (location || '').trim()

  if (normalizedIp && normalizedLocation) {
    return `${normalizedIp} · ${normalizedLocation}`
  }
  if (normalizedIp) {
    return normalizedIp
  }
  if (normalizedLocation) {
    return normalizedLocation
  }
  return emptyText ?? t('common.status.unknownIp')
}

const clearEmailCodeCountdown = () => {
  if (emailCodeTimer.value) {
    window.clearInterval(emailCodeTimer.value)
    emailCodeTimer.value = undefined
  }
  emailCodeCountdown.value = 0
}

const startEmailCodeCountdown = () => {
  clearEmailCodeCountdown()
  emailCodeCountdown.value = 60
  emailCodeTimer.value = window.setInterval(() => {
    emailCodeCountdown.value -= 1
    if (emailCodeCountdown.value <= 0) {
      clearEmailCodeCountdown()
    }
  }, 1000)
}

const updateAccount = async () => {
  await loadCurrentUser()
  accountStore.update(current_user.value)
}

const loadDeviceSecurityData = async () => {
  try {
    await Promise.all([
      loadAccountSessions(),
      loadAccountLoginHistory({
        status: historyFilters.value.status,
        search: historyFilters.value.search.trim(),
        current_page: historyFilters.value.current_page,
        page_size: historyFilters.value.page_size,
      }),
    ])
    devicePanelError.value = ''
  } catch (error: unknown) {
    devicePanelError.value = getErrorMessage(error, t('settings.messages.deviceLoadError'))
  }
}
const { page: historyPage, pageSize: historyPageSize } = paginationFromState(historyFilters)
const historyTotal = computed(() => history_state.value.total || 0)
const { onPageChange: onHistoryPageChange, onPageSizeChange: onHistoryPageSizeChange } = usePagination({
  page: historyPage,
  pageSize: historyPageSize,
  total: historyTotal,
  reload: loadDeviceSecurityData,
})

const resetForms = () => {
  updateName.value = false
  updateEmailMode.value = false
  verifyEmailMode.value = false
  phoneBindMode.value = false
  phoneUnbindMode.value = false
  accountForm.value = createAccountForm()
  securityForm.value = createSecurityForm()
  emailForm.value = createEmailForm()
  verifyEmailForm.value = createVerifyEmailForm()
  phoneForm.value = createPhoneForm()
  historyFilters.value = {
    status: 'all',
    search: '',
    current_page: 1,
    page_size: 5,
  }
  devicePanelError.value = ''
  clearEmailCodeCountdown()
}

const handleCancel = () => emits('update:visible', false)

const handleCopyUserNo = async () => {
  await copyTextToClipboard(accountStore.account.user_no)
  Message.success(t('settings.messages.copyUserNoSuccess'))
}

// ============ 用户ID 自助修改（2026-12-11） ============
// 规则：仅数字、6~32 位、首位非 0、全局唯一；自然月只能改一次（后端强校验，前端同步提示）。
const USER_NO_PATTERN = /^[1-9]\d{5,31}$/
const editUserNoMode = ref(false)
const editUserNoValue = ref('')
const editUserNoSaving = ref(false)

const userNoNextChangeText = computed(() => {
  const timestamp = Number(accountStore.account.user_no_next_change_at || 0)
  if (!timestamp) return ''
  return t('settings.profile.userNoNextChangeHint', {
    date: formatTimestampLong(timestamp).slice(0, 10),
  })
})

const openEditUserNo = () => {
  editUserNoValue.value = accountStore.account.user_no || ''
  editUserNoMode.value = true
}

const handleUserNoInput = (value: string | Event) => {
  const raw =
    typeof value === 'string'
      ? value
      : String((value?.target as HTMLInputElement | null)?.value ?? '')
  editUserNoValue.value = raw.replace(/\D/g, '').slice(0, 32)
}

const handleSubmitUserNo = async () => {
  const value = editUserNoValue.value.trim()
  if (!USER_NO_PATTERN.test(value)) {
    Message.error(t('settings.profile.userNoInvalid'))
    return
  }
  editUserNoSaving.value = true
  try {
    const resp = await updateUserNo(value)
    accountStore.update({
      user_no: resp.data.user_no,
      user_no_next_change_at: resp.data.user_no_next_change_at,
    })
    Message.success(t('settings.messages.userNoUpdateSuccess'))
    editUserNoMode.value = false
  } catch (error) {
    Message.error(getErrorMessage(error, t('settings.messages.userNoUpdateFailed')))
  } finally {
    editUserNoSaving.value = false
  }
}

// 上传组件 custom-request 回调参数
interface AvatarUploadRequestOption {
  fileItem: { file?: File }
  onSuccess: (response?: unknown) => void
  onError: (err: Error) => void
}

const handleAvatarCustomRequest = (option: AvatarUploadRequestOption) => {
  const uploadTask = async () => {
    const { fileItem, onSuccess, onError } = option

    try {
      await handleUploadImage(fileItem.file as File)
      accountForm.value.avatar = image_url.value
      onSuccess(image_url.value)

      await handleUpdateAvatar(String(accountForm.value.avatar))
      await updateAccount()
    } catch (error) {
      onError(error as Error)
    }
  }

  void uploadTask()

  return {}
}

const handleSaveName = async () => {
  if (!accountForm.value.name.trim()) {
    Message.warning(t('settings.profile.nameRequired'))
    return
  }
  await handleUpdateName(accountForm.value.name)
  await updateAccount()
  updateName.value = false
}

const handleStartUpdateEmail = () => {
  updateEmailMode.value = true
  emailForm.value = createEmailForm()
}

const handleCancelUpdateEmail = () => {
  updateEmailMode.value = false
  emailForm.value = createEmailForm()
  clearEmailCodeCountdown()
}

const handleSendEmailCode = async () => {
  const email = emailForm.value.email.trim()
  if (!email) {
    Message.error(t('settings.messages.enterNewEmail'))
    return
  }

  if (!validateEmail(email)) {
    Message.error(t('settings.messages.invalidEmail'))
    return
  }

  if (email === accountStore.account.email) {
    Message.error(t('settings.messages.newEmailSameAsCurrent'))
    return
  }

  await handleSendChangeEmailCode(email)
  startEmailCodeCountdown()
}

const handleSaveEmail = async () => {
  const email = emailForm.value.email.trim()
  const code = emailForm.value.code.trim()
  const currentPassword = emailForm.value.current_password.trim()
  if (!email) {
    Message.error(t('settings.messages.enterNewEmail'))
    return
  }

  if (!validateEmail(email)) {
    Message.error(t('settings.messages.invalidEmail'))
    return
  }

  if (!code) {
    Message.error(t('settings.messages.enterCode'))
    return
  }

  if (!needsPasswordSetup.value && !currentPassword) {
    Message.error(t('settings.messages.enterCurrentPasswordForEmailChange'))
    return
  }

  await handleUpdateEmail(email, code, currentPassword)
  await updateAccount()
  updateEmailMode.value = false
  emailForm.value = createEmailForm()
  clearEmailCodeCountdown()
}

const handleStartVerifyEmail = () => {
  verifyEmailMode.value = true
  verifyEmailForm.value = createVerifyEmailForm()
}

const handleCancelVerifyEmail = () => {
  verifyEmailMode.value = false
  verifyEmailForm.value = createVerifyEmailForm()
}

const handleSendVerifyEmailCode = async () => {
  await requestSendVerifyEmailCode()
  startEmailCodeCountdown()
}

const handleConfirmVerifyEmail = async () => {
  const code = verifyEmailForm.value.code.trim()
  if (!code) {
    Message.error(t('settings.messages.enterCode'))
    return
  }

  await handleVerifyEmail(code)
  await updateAccount()
  verifyEmailMode.value = false
  verifyEmailForm.value = createVerifyEmailForm()
  clearEmailCodeCountdown()
}

const handleStartBindPhone = () => {
  phoneBindMode.value = true
  phoneUnbindMode.value = false
  phoneForm.value = createPhoneForm()
  phoneForm.value.phone = accountStore.account.phone
}

const handleCancelBindPhone = () => {
  phoneBindMode.value = false
  phoneUnbindMode.value = false
  phoneForm.value = createPhoneForm()
}

const handleSendBindPhoneCode = async () => {
  const phone = phoneForm.value.phone.trim()
  if (!phone) {
    Message.error(t('settings.messages.enterPhone'))
    return
  }

  if (!validatePhone(phone)) {
    Message.error(t('settings.messages.invalidPhone'))
    return
  }

  await requestSendBindPhoneCode(phone)
  startEmailCodeCountdown()
}

const handleConfirmBindPhone = async () => {
  const phone = phoneForm.value.phone.trim()
  const code = phoneForm.value.code.trim()
  if (!phone) {
    Message.error(t('settings.messages.enterPhone'))
    return
  }

  if (!validatePhone(phone)) {
    Message.error(t('settings.messages.invalidPhone'))
    return
  }

  if (!code) {
    Message.error(t('settings.messages.enterCode'))
    return
  }

  await handleBindPhone(phone, code)
  await updateAccount()
  phoneBindMode.value = false
  phoneUnbindMode.value = false
  phoneForm.value = createPhoneForm()
  clearEmailCodeCountdown()
}

const handleStartUnbindPhone = () => {
  phoneUnbindMode.value = true
  phoneBindMode.value = false
  phoneForm.value = createPhoneForm()
}

const handleConfirmUnbindPhone = async () => {
  const code = phoneForm.value.code.trim()
  if (!code) {
    Message.error(t('settings.messages.enterCode'))
    return
  }

  if (!window.confirm(t('settings.security.phoneUnbindConfirm'))) {
    return
  }

  await handleUnbindPhone(code)
  await updateAccount()
  phoneUnbindMode.value = false
  phoneBindMode.value = false
  phoneForm.value = createPhoneForm()
  clearEmailCodeCountdown()
}

const handleSavePassword = async () => {
  const { current_password, new_password, confirm_password } = securityForm.value
  if (!new_password) {
    Message.error(t('settings.messages.enterNewPassword'))
    return
  }

  if (new_password !== confirm_password) {
    Message.error(t('settings.messages.passwordMismatch'))
    return
  }

  // 与后端 password_pattern 同源（6-32 位、含字母+数字），不再使用更严格的 8-16。
  if (!isPasswordValid(new_password)) {
    Message.error(t('settings.messages.passwordRuleInvalid'))
    return
  }

  await handleUpdatePassword(current_password, new_password)
  securityForm.value = createSecurityForm()
  await updateAccount()
}

const handleBindProvider = async (providerName: string) => {
  bindingLoadingProvider.value = providerName
  try {
    sessionStorage.setItem(
      OAUTH_ACTION_STORAGE_KEY,
      JSON.stringify({ intent: 'bind', provider: providerName }),
    )
    await handleProvider(providerName)
    window.location.href = redirect_url.value
  } finally {
    bindingLoadingProvider.value = ''
  }
}

const handleUnbindProvider = async (providerName: string) => {
  const providerLabel = providerLabels[providerName] || providerName
  if (!window.confirm(t('settings.messages.confirmUnbind', { provider: providerLabel }))) {
    return
  }

  unbindLoadingProvider.value = providerName
  try {
    await handleUnbindOAuth(providerName)
    await updateAccount()
  } finally {
    unbindLoadingProvider.value = ''
  }
}

const handleRefreshSessions = async () => {
  await loadDeviceSecurityData()
}

const handleLocaleChange = (nextLocale: AppLocale) => {
  setAppLocale(nextLocale)
}

const handleRevokeSessionItem = async (session: AccountSessionItem) => {
  const deviceName = session.device_name || t('common.status.unknownDevice')
  if (!window.confirm(t('settings.messages.confirmRevokeSession', { device: deviceName }))) {
    return
  }

  revokingSessionId.value = session.id
  try {
    await handleRevokeAccountSession(session.id)
    await loadDeviceSecurityData()
  } finally {
    revokingSessionId.value = ''
  }
}

const handleRevokeOthers = async () => {
  if (!sessionCapable.value) {
    Message.warning(t('settings.devices.currentCredentialLegacy'))
    return
  }

  if (!otherSessions.value.length) {
    Message.info(t('settings.devices.noOtherSessions'))
    return
  }

  if (!window.confirm(t('settings.messages.confirmRevokeOthers'))) {
    return
  }

  await handleRevokeOtherAccountSessions()
  await loadDeviceSecurityData()
}

const getLoginHistoryStatusText = (status: AccountLoginHistoryItem['status']) => {
  if (status === 'revoked') return t('common.status.revoked')
  if (status === 'expired') return t('common.status.expired')
  if (status === 'legacy') return t('common.status.legacy')
  return t('common.status.active')
}

const getLoginHistoryStatusColor = (status: AccountLoginHistoryItem['status']) => {
  if (status === 'revoked') return 'gray'
  if (status === 'expired') return 'orange'
  if (status === 'legacy') return 'arcoblue'
  return 'green'
}

const handleHistorySearch = async () => {
  historyFilters.value.current_page = 1
  await loadDeviceSecurityData()
}

const handleHistoryStatusChange = async (value: string | number | boolean | Record<string, unknown> | (string | number | boolean | Record<string, unknown>)[]) => {
  historyFilters.value.status = String(value || 'all')
  historyFilters.value.current_page = 1
  await loadDeviceSecurityData()
}

watch(
  () => props.visible,
  async (newValue) => {
    if (newValue) {
      selectedTab.value = normalizeTab(props.initialTab)
      accountForm.value = createAccountForm()
      emailForm.value = createEmailForm()
      if (selectedTab.value === 'devices') {
        await loadDeviceSecurityData()
      }
      if (selectedTab.value === 'privacy') {
        await loadPrivacyStatus()
      }
      return
    }

    resetForms()
  },
  { immediate: true },
)

watch(
  () => props.initialTab,
  async (newValue) => {
    if (!props.visible) return
    selectedTab.value = normalizeTab(newValue)
    if (selectedTab.value === 'devices') {
      await loadDeviceSecurityData()
    }
    if (selectedTab.value === 'privacy') {
      await loadPrivacyStatus()
    }
  },
)

watch(selectedTab, async (newValue) => {
  if (!props.visible) return
  if (newValue === 'devices') {
    await loadDeviceSecurityData()
  } else if (newValue === 'privacy') {
    // 用户打开弹窗后再点「隐私与安全」时，visible/initialTab watcher 不会触发；
    // 必须在页签切换时重新拉状态，否则已设置密码仍显示「未启用」。
    await loadPrivacyStatus()
  }
})

onBeforeUnmount(() => {
  clearEmailCodeCountdown()
})
</script>

<template>
  <a-modal
    :visible="visible"
    :title="t('settings.title')"
    title-align="start"
    :footer="false"
    :width="isMobile ? '100%' : 980"
    modal-class="settings-modal"
    @cancel="handleCancel"
  >
    <div class="flex flex-col md:flex-row h-[680px] max-h-[calc(100vh-160px)] overflow-hidden">
      <div class="w-full md:w-[220px] h-auto md:h-full md:shrink-0 border-r-0 md:border-r border-border-c pr-0 md:pr-5 mb-3 md:mb-0">
        <div class="flex md:flex-col gap-2 overflow-x-auto md:overflow-x-visible">
          <button
            type="button"
            :class="[
              'text-left rounded-lg px-4 h-10 transition-colors whitespace-nowrap shrink-0',
              selectedTab === 'profile'
                ? 'bg-brand-soft text-brand-text'
                : 'text-text-2 hover:bg-surface-2',
            ]"
            @click="selectedTab = 'profile'"
          >
            {{ $t('settings.tabs.profile') }}
          </button>
          <button
            type="button"
            :class="[
              'text-left rounded-lg px-4 h-10 transition-colors whitespace-nowrap shrink-0',
              selectedTab === 'appearance'
                ? 'bg-brand-soft text-brand-text'
                : 'text-text-2 hover:bg-surface-2',
            ]"
            @click="selectedTab = 'appearance'"
          >
            {{ $t('settings.tabs.appearance') }}
          </button>
          <button
            type="button"
            :class="[
              'text-left rounded-lg px-4 h-10 transition-colors whitespace-nowrap shrink-0',
              selectedTab === 'security'
                ? 'bg-brand-soft text-brand-text'
                : 'text-text-2 hover:bg-surface-2',
            ]"
            @click="selectedTab = 'security'"
          >
            {{ $t('settings.tabs.security') }}
          </button>
          <button
            type="button"
            :class="[
              'text-left rounded-lg px-4 h-10 transition-colors whitespace-nowrap shrink-0',
              selectedTab === 'privacy'
                ? 'bg-brand-soft text-brand-text'
                : 'text-text-2 hover:bg-surface-2',
            ]"
            @click="selectedTab = 'privacy'"
          >
            {{ $t('settings.tabs.privacy') }}
          </button>
          <button
            type="button"
            :class="[
              'text-left rounded-lg px-4 h-10 transition-colors whitespace-nowrap shrink-0',
              selectedTab === 'bindings'
                ? 'bg-brand-soft text-brand-text'
                : 'text-text-2 hover:bg-surface-2',
            ]"
            @click="selectedTab = 'bindings'"
          >
            {{ $t('settings.tabs.bindings') }}
          </button>
          <button
            type="button"
            :class="[
              'text-left rounded-lg px-4 h-10 transition-colors whitespace-nowrap shrink-0',
              selectedTab === 'devices'
                ? 'bg-brand-soft text-brand-text'
                : 'text-text-2 hover:bg-surface-2',
            ]"
            @click="selectedTab = 'devices'"
          >
            {{ $t('settings.tabs.devices') }}
          </button>
          <button
            type="button"
            :class="[
              'text-left rounded-lg px-4 h-10 transition-colors whitespace-nowrap shrink-0',
              selectedTab === 'myDevices'
                ? 'bg-brand-soft text-brand-text'
                : 'text-text-2 hover:bg-surface-2',
            ]"
            @click="selectedTab = 'myDevices'"
          >
            {{ $t('settings.tabs.myDevices') }}
          </button>
          <button
            v-if="isDesktopClient"
            type="button"
            :class="[
              'text-left rounded-lg px-4 h-10 transition-colors whitespace-nowrap shrink-0',
              selectedTab === 'desktop'
                ? 'bg-brand-soft text-brand-text'
                : 'text-text-2 hover:bg-surface-2',
            ]"
            @click="selectedTab = 'desktop'"
          >
            {{ $t('settings.tabs.desktop') }}
          </button>
          <button
            type="button"
            :class="[
              'text-left rounded-lg px-4 h-10 transition-colors whitespace-nowrap shrink-0',
              selectedTab === 'language'
                ? 'bg-brand-soft text-brand-text'
                : 'text-text-2 hover:bg-surface-2',
            ]"
            @click="selectedTab = 'language'"
          >
            {{ $t('settings.tabs.language') }}
          </button>
        </div>
      </div>

      <div class="settings-modal-content flex-1 h-full overflow-y-auto px-4 md:px-8">
        <template v-if="selectedTab === 'profile'">
          <div class="text-xl font-bold text-text mb-2">{{ $t('settings.profile.title') }}</div>
          <div class="text-sm text-muted mb-6">{{ $t('settings.profile.description') }}</div>

          <a-form :model="{}" layout="vertical">
            <a-form-item field="avatar">
              <template #label>
                {{ $t('settings.profile.avatar') }}
              </template>
              <a-upload
                v-model:file-list="accountForm.fileList"
                list-type="picture-card"
                :limit="1"
                image-preview
                :custom-request="handleAvatarCustomRequest"
              />
            </a-form-item>

            <a-form-item field="name">
              <template #label>
                {{ $t('settings.profile.name') }}
              </template>
              <div v-if="updateName" class="flex items-center gap-2 w-full">
                <a-input
                  v-model="accountForm.name"
                  :placeholder="t('settings.profile.updateNamePlaceholder')"
                  :max-length="30"
                />
                <div class="flex items-center gap-1">
                  <a-button
                    class="rounded-lg"
                    @click="
                      () => {
                        updateName = false
                        accountForm.name = accountStore.account.name
                      }
                    "
                  >
                    {{ $t('common.actions.cancel') }}
                  </a-button>
                  <a-button type="primary" class="rounded-lg" @click="handleSaveName">
                    {{ $t('common.actions.save') }}
                  </a-button>
                </div>
              </div>
              <!-- 默认态也给输入框外观：此前是纯文本 + 铅笔，用户会误判「带必填星号的输入框不可编辑」 -->
              <div v-else class="flex w-full items-center gap-2">
                <a-input :model-value="accountStore.account.name" readonly class="flex-1" />
                <a-button size="mini" type="text" class="!text-text-2" @click="updateName = true">
                  <template #icon>
                    <icon-edit />
                  </template>
                </a-button>
              </div>
            </a-form-item>

            <a-form-item field="email" :label="t('settings.profile.email')">
              <div class="w-full flex flex-col gap-3">
                <div v-if="!updateEmailMode" class="flex items-center gap-2">
                  <!-- 邮箱只读展示直接取账号 store：accountForm 是打开弹窗时的快照，
                       换绑成功后不会自动同步，会一直显示旧邮箱直到刷新页面 -->
                  <a-input readonly :model-value="accountStore.account.email" data-test="profile-email" />
                  <a-button class="rounded-lg shrink-0" @click="handleStartUpdateEmail">
                    {{ $t('settings.profile.changeEmail') }}
                  </a-button>
                </div>
                <div
                  v-else
                  class="rounded-xl border border-brand-soft bg-brand-soft/50 px-4 py-4 flex flex-col gap-3"
                >
                  <a-input
                    v-model="emailForm.email"
                    :placeholder="t('settings.profile.newEmailPlaceholder')"
                  />
                  <a-input-password
                    v-if="!needsPasswordSetup"
                    v-model="emailForm.current_password"
                    :placeholder="t('settings.profile.currentPasswordPlaceholder')"
                  />
                  <div class="flex items-center gap-2">
                    <a-input
                      v-model="emailForm.code"
                      :placeholder="t('settings.profile.codePlaceholder')"
                    />
                    <a-button
                      class="rounded-lg shrink-0"
                      :loading="sendEmailCodeLoading"
                      :disabled="emailCodeCountdown > 0"
                      @click="handleSendEmailCode"
                    >
                      {{ emailCodeButtonText }}
                    </a-button>
                  </div>
                  <div class="flex items-center gap-2">
                    <a-button class="rounded-lg" @click="handleCancelUpdateEmail">
                      {{ $t('common.actions.cancel') }}
                    </a-button>
                    <a-button
                      type="primary"
                      class="rounded-lg"
                      :loading="updateEmailLoading"
                      @click="handleSaveEmail"
                    >
                      {{ $t('settings.profile.confirmChangeEmail') }}
                    </a-button>
                  </div>
                  <div class="text-xs text-muted">
                    {{
                      needsPasswordSetup
                        ? $t('settings.profile.emailHintWithoutPassword')
                        : $t('settings.profile.emailHintWithPassword')
                    }}
                  </div>
                </div>
              </div>
            </a-form-item>
          </a-form>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-4 mt-6">
            <div class="rounded-xl border border-border-c bg-surface-2 px-4 py-4">
              <div class="text-sm text-muted mb-1">{{ $t('settings.profile.username') }}</div>
              <div class="text-sm text-text break-all">
                {{ accountStore.account.username || $t('settings.profile.usernameNotSet') }}
              </div>
            </div>

            <div class="rounded-xl border border-border-c bg-surface-2 px-4 py-4">
              <div class="text-sm text-muted mb-1">{{ $t('settings.profile.userNo') }}</div>
              <!-- 编辑态：仅数字、6~32 位、首位非 0；自然月只能改一次（后端强校验） -->
              <div v-if="editUserNoMode" class="flex flex-col gap-2">
                <div class="flex items-center gap-2">
                  <a-input
                    v-model="editUserNoValue"
                    :placeholder="$t('settings.profile.userNoPlaceholder')"
                    :maxlength="32"
                    data-test="user-no-input"
                    @input="handleUserNoInput"
                  />
                  <a-button
                    class="rounded-lg shrink-0"
                    @click="
                      () => {
                        editUserNoMode = false
                        editUserNoValue = accountStore.account.user_no
                      }
                    "
                  >
                    {{ $t('common.actions.cancel') }}
                  </a-button>
                  <a-button
                    type="primary"
                    class="rounded-lg shrink-0"
                    data-test="user-no-save"
                    :loading="editUserNoSaving"
                    @click="handleSubmitUserNo"
                  >
                    {{ $t('common.actions.save') }}
                  </a-button>
                </div>
                <p class="text-xs text-muted">{{ $t('settings.profile.userNoRule') }}</p>
                <p v-if="userNoNextChangeText" class="text-xs text-muted">
                  {{ userNoNextChangeText }}
                </p>
              </div>
              <div v-else class="flex items-center gap-2">
                <div class="text-sm text-text">{{ accountStore.account.user_no || '—' }}</div>
                <a-button
                  v-if="accountStore.account.user_no"
                  type="text"
                  size="mini"
                  class="!text-text-2"
                  @click="handleCopyUserNo"
                >
                  <template #icon>
                    <icon-copy />
                  </template>
                </a-button>
                <a-button
                  type="text"
                  size="mini"
                  class="!text-text-2"
                  :title="$t('settings.profile.editUserNo')"
                  @click="openEditUserNo"
                >
                  <template #icon>
                    <icon-edit />
                  </template>
                </a-button>
                <span class="text-xs text-muted">{{ $t('settings.profile.userNoHint') }}</span>
              </div>
              <div v-if="!editUserNoMode && userNoNextChangeText" class="mt-1 text-xs text-muted">
                {{ userNoNextChangeText }}
              </div>
            </div>

            <div class="rounded-xl border border-border-c bg-surface-2 px-4 py-4">
              <div class="text-sm text-muted mb-1">
                {{ $t('settings.profile.registeredAt') }}
              </div>
              <div class="text-sm text-text">
                {{
                  formatTimestampLong(accountStore.account.created_at) ||
                  $t('common.status.noRecord')
                }}
              </div>
            </div>

            <div class="rounded-xl border border-border-c bg-surface-2 px-4 py-4">
              <div class="text-sm text-muted mb-1">{{ $t('settings.profile.lastLoginAt') }}</div>
              <div class="text-sm text-text">
                {{
                  formatTimestampLong(accountStore.account.last_login_at) ||
                  $t('common.status.noRecord')
                }}
              </div>
            </div>

            <div class="rounded-xl border border-border-c bg-surface-2 px-4 py-4">
              <div class="text-sm text-muted mb-1">{{ $t('settings.profile.lastLoginIp') }}</div>
              <div class="text-sm text-text">
                {{
                  formatIpLocation(
                    accountStore.account.last_login_ip,
                    accountStore.account.last_login_location,
                    t('common.status.noRecord'),
                  )
                }}
              </div>
            </div>
          </div>
        </template>

        <template v-else-if="selectedTab === 'security'">
          <div class="text-xl font-bold text-text mb-2">
            {{ $t('settings.security.title') }}
          </div>
          <div class="text-sm text-muted mb-6">{{ $t('settings.security.description') }}</div>

          <div class="rounded-xl border border-border-c bg-surface-2 px-4 py-4 mb-5">
            <div class="text-sm text-muted mb-1">
              {{ $t('settings.security.passwordStatus') }}
            </div>
            <div class="text-sm text-text">
              {{
                needsPasswordSetup
                  ? $t('settings.security.passwordUnset')
                  : $t('settings.security.passwordSet')
              }}
            </div>
            <div class="text-xs text-muted mt-2">
              {{
                needsPasswordSetup
                  ? $t('settings.security.passwordAdviceWithout')
                  : $t('settings.security.passwordAdviceWith')
              }}
            </div>
          </div>

          <a-form :model="securityForm" layout="vertical">
            <a-form-item
              v-if="!needsPasswordSetup"
              field="current_password"
              :label="t('settings.security.currentPassword')"
            >
              <a-input-password
                v-model="securityForm.current_password"
                :placeholder="t('settings.security.currentPasswordPlaceholder')"
              />
            </a-form-item>
            <a-form-item
              field="new_password"
              :label="
                needsPasswordSetup
                  ? t('settings.security.setPassword')
                  : t('settings.security.newPassword')
              "
            >
              <a-input-password
                v-model="securityForm.new_password"
                :placeholder="t('settings.security.newPasswordPlaceholder')"
              />
            </a-form-item>
            <a-form-item
              field="confirm_password"
              :label="t('settings.security.confirmNewPassword')"
            >
              <a-input-password
                v-model="securityForm.confirm_password"
                :placeholder="t('settings.security.confirmNewPasswordPlaceholder')"
              />
            </a-form-item>
          </a-form>

          <div
            class="flex items-center justify-between rounded-xl border border-amber-100 bg-amber-50 px-4 py-3 mt-6"
          >
            <div class="text-sm text-amber-900">
              {{ $t('settings.security.forgotPasswordHint') }}
            </div>
            <a-button type="primary" class="rounded-lg" @click="handleSavePassword">
              {{
                needsPasswordSetup
                  ? $t('settings.security.submitSetPassword')
                  : $t('settings.security.submitUpdatePassword')
              }}
            </a-button>
          </div>

          <div class="mt-8 rounded-xl border border-border-c bg-surface px-4 py-4">
            <div class="flex items-center justify-between gap-4 flex-wrap">
              <div>
                <div class="text-base font-semibold text-text">
                  {{ $t('settings.security.emailStatus') }}
                </div>
                <div class="flex items-center gap-2 mt-1 flex-wrap">
                  <div class="text-sm text-muted">{{ accountStore.account.email }}</div>
                  <a-tag :color="accountStore.account.email_verified ? 'green' : 'orange'">
                    {{
                      accountStore.account.email_verified
                        ? $t('settings.security.emailVerified')
                        : $t('settings.security.emailUnverified')
                    }}
                  </a-tag>
                </div>
              </div>
              <a-button
                v-if="!accountStore.account.email_verified && !verifyEmailMode"
                type="primary"
                class="rounded-lg shrink-0"
                @click="handleStartVerifyEmail"
              >
                {{ $t('settings.security.verifyEmail') }}
              </a-button>
            </div>

            <div
              v-if="verifyEmailMode"
              class="mt-4 rounded-xl border border-brand-soft bg-brand-soft/50 px-4 py-4 flex flex-col gap-3"
            >
              <div class="flex items-center gap-2">
                <a-input
                  v-model="verifyEmailForm.code"
                  :placeholder="t('settings.security.verifyEmailCodePlaceholder')"
                />
                <a-button
                  class="rounded-lg shrink-0"
                  :loading="sendVerifyEmailCodeLoading"
                  :disabled="emailCodeCountdown > 0"
                  @click="handleSendVerifyEmailCode"
                >
                  {{ emailCodeButtonText }}
                </a-button>
              </div>
              <div class="flex items-center gap-2">
                <a-button class="rounded-lg" @click="handleCancelVerifyEmail">
                  {{ $t('common.actions.cancel') }}
                </a-button>
                <a-button
                  type="primary"
                  class="rounded-lg"
                  :loading="verifyEmailLoading"
                  @click="handleConfirmVerifyEmail"
                >
                  {{ $t('settings.security.confirmVerifyEmail') }}
                </a-button>
              </div>
            </div>
          </div>

          <div class="mt-5 rounded-xl border border-border-c bg-surface px-4 py-4">
            <div class="flex items-center justify-between gap-4 flex-wrap">
              <div>
                <div class="text-base font-semibold text-text">
                  {{ $t('settings.security.phoneStatus') }}
                </div>
                <div class="flex items-center gap-2 mt-1 flex-wrap">
                  <div class="text-sm text-muted">
                    {{
                      accountStore.account.phone_verified
                        ? accountStore.account.phone
                        : $t('settings.security.phoneUnbound')
                    }}
                  </div>
                  <a-tag :color="accountStore.account.phone_verified ? 'green' : 'gray'">
                    {{
                      accountStore.account.phone_verified
                        ? $t('settings.security.phoneVerified')
                        : $t('settings.security.phoneUnbound')
                    }}
                  </a-tag>
                </div>
                <div class="text-xs text-muted mt-2">
                  {{ $t('settings.security.phoneHint') }}
                </div>
              </div>
              <div class="flex items-center gap-2 shrink-0">
                <a-button
                  v-if="!accountStore.account.phone_verified && !phoneBindMode"
                  type="primary"
                  class="rounded-lg"
                  @click="handleStartBindPhone"
                >
                  {{ $t('settings.security.bindPhone') }}
                </a-button>
                <template v-else-if="accountStore.account.phone_verified">
                  <a-button class="rounded-lg" @click="handleStartBindPhone">
                    {{ $t('settings.security.rebindPhone') }}
                  </a-button>
                  <a-button
                    v-if="!phoneUnbindMode"
                    status="danger"
                    class="rounded-lg"
                    :loading="unbindPhoneLoading"
                    @click="handleStartUnbindPhone"
                  >
                    {{ $t('settings.security.unbindPhone') }}
                  </a-button>
                </template>
              </div>
            </div>

            <div
              v-if="phoneBindMode || phoneUnbindMode"
              class="mt-4 rounded-xl border border-brand-soft bg-brand-soft/50 px-4 py-4 flex flex-col gap-3"
            >
              <a-input
                v-if="phoneBindMode"
                v-model="phoneForm.phone"
                :placeholder="t('settings.security.phonePlaceholder')"
              />
              <div class="flex items-center gap-2">
                <a-input
                  v-model="phoneForm.code"
                  :placeholder="t('settings.security.verifyEmailCodePlaceholder')"
                />
                <a-button
                  class="rounded-lg shrink-0"
                  :loading="sendBindPhoneCodeLoading"
                  :disabled="emailCodeCountdown > 0"
                  @click="handleSendBindPhoneCode"
                >
                  {{ emailCodeButtonText }}
                </a-button>
              </div>
              <div class="flex items-center gap-2">
                <a-button class="rounded-lg" @click="handleCancelBindPhone">
                  {{ $t('common.actions.cancel') }}
                </a-button>
                <a-button
                  type="primary"
                  class="rounded-lg"
                  :loading="phoneUnbindMode ? unbindPhoneLoading : bindPhoneLoading"
                  @click="phoneUnbindMode ? handleConfirmUnbindPhone() : handleConfirmBindPhone()"
                >
                  {{
                    phoneUnbindMode
                      ? $t('settings.security.unbindPhone')
                      : $t('settings.security.confirmBindPhone')
                  }}
                </a-button>
              </div>
            </div>
          </div>
        </template>

        <template v-else-if="selectedTab === 'bindings'">
          <div class="text-xl font-bold text-text mb-2">
            {{ $t('settings.bindings.title') }}
          </div>
          <div class="text-sm text-muted mb-6">{{ $t('settings.bindings.description') }}</div>

          <div class="flex flex-col gap-4">
            <div
              v-for="binding in oauthBindings"
              :key="binding.provider"
              class="rounded-xl border border-border-c bg-surface px-4 py-4"
            >
              <div class="flex items-center justify-between gap-4 flex-wrap">
                <div>
                  <div class="text-base font-semibold text-text">
                    {{ providerLabels[binding.provider] || binding.provider }}
                  </div>
                  <div class="text-sm text-muted mt-1">
                    {{
                      binding.bound
                        ? $t('settings.bindings.boundAt', {
                            time:
                              formatTimestampLong(binding.bound_at) || $t('common.status.unknown'),
                          })
                        : $t('settings.bindings.unboundHint')
                    }}
                  </div>
                  <div
                    v-if="binding.bound && !canUnbindWithoutLockout"
                    class="text-xs text-amber-600 mt-2"
                  >
                    {{ $t('settings.bindings.lockoutWarning') }}
                  </div>
                </div>

                <div class="flex items-center gap-2">
                  <a-tag :color="binding.bound ? 'green' : 'gray'">
                    {{
                      binding.bound
                        ? $t('settings.bindings.bound')
                        : $t('settings.bindings.unbound')
                    }}
                  </a-tag>
                  <a-button
                    v-if="!binding.bound"
                    type="primary"
                    class="rounded-lg"
                    :loading="bindingLoadingProvider === binding.provider"
                    @click="handleBindProvider(binding.provider)"
                  >
                    {{ $t('settings.bindings.goBind') }}
                  </a-button>
                  <a-button
                    v-else
                    status="danger"
                    class="rounded-lg"
                    :loading="unbindLoadingProvider === binding.provider"
                    :disabled="!canUnbindWithoutLockout"
                    @click="handleUnbindProvider(binding.provider)"
                  >
                    {{ $t('settings.bindings.unbind') }}
                  </a-button>
                </div>
              </div>
            </div>
          </div>
        </template>

        <template v-else-if="selectedTab === 'privacy'">
          <div class="text-xl font-bold text-text mb-2">{{ $t('settings.privacy.title') }}</div>
          <div class="text-sm text-muted mb-6">{{ $t('settings.privacy.description') }}</div>

          <a-spin :loading="privacyLoading" class="block">
            <div class="rounded-xl border border-border-c bg-surface px-4 py-3 mb-5 flex items-center justify-between gap-3">
              <div>
                <div class="text-sm font-semibold text-text">
                  {{ $t('settings.privacy.statusLabel') }}
                </div>
                <div class="text-xs text-muted mt-1">
                  {{ privacyStatus?.enabled ? $t('settings.privacy.enabledHint') : $t('settings.privacy.disabledHint') }}
                </div>
              </div>
              <a-tag :color="privacyStatus?.enabled ? 'green' : 'gray'">
                {{ privacyStatus?.enabled ? $t('settings.privacy.enabled') : $t('settings.privacy.disabled') }}
              </a-tag>
            </div>

            <template v-if="!privacyStatus?.enabled">
              <a-form :model="privacyForm" layout="vertical">
                <a-form-item :label="$t('settings.privacy.pinLabel')">
                  <a-input-password
                    v-model="privacyForm.pin"
                    :max-length="6"
                    :placeholder="$t('settings.privacy.pinPlaceholder')"
                  />
                </a-form-item>
                <a-form-item :label="$t('settings.privacy.confirmPinLabel')">
                  <a-input-password
                    v-model="privacyForm.confirm_pin"
                    :max-length="6"
                    :placeholder="$t('settings.privacy.confirmPinPlaceholder')"
                  />
                </a-form-item>
                <a-button type="primary" class="rounded-lg" :loading="privacySaving" @click="handleSetupPrivacy">
                  {{ $t('settings.privacy.setupBtn') }}
                </a-button>
              </a-form>
            </template>

            <template v-else>
              <div class="text-base font-semibold text-text mt-2 mb-3">
                {{ $t('settings.privacy.changeTitle') }}
              </div>
              <a-form :model="privacyForm" layout="vertical">
                <a-form-item :label="$t('settings.privacy.currentPinLabel')">
                  <a-input-password
                    v-model="privacyForm.current_pin"
                    :max-length="6"
                    :placeholder="$t('settings.privacy.currentPinPlaceholder')"
                  />
                </a-form-item>
                <a-form-item :label="$t('settings.privacy.newPinLabel')">
                  <a-input-password
                    v-model="privacyForm.new_pin"
                    :max-length="6"
                    :placeholder="$t('settings.privacy.newPinPlaceholder')"
                  />
                </a-form-item>
                <a-form-item :label="$t('settings.privacy.confirmPinLabel')">
                  <a-input-password
                    v-model="privacyForm.confirm_pin"
                    :max-length="6"
                    :placeholder="$t('settings.privacy.confirmPinPlaceholder')"
                  />
                </a-form-item>
                <div class="flex flex-wrap gap-2">
                  <a-button type="primary" class="rounded-lg" :loading="privacySaving" @click="handleChangePrivacy">
                    {{ $t('settings.privacy.changeBtn') }}
                  </a-button>
                  <a-button status="danger" class="rounded-lg" :loading="privacySaving" @click="handleDisablePrivacy">
                    {{ $t('settings.privacy.disableBtn') }}
                  </a-button>
                </div>
              </a-form>

              <div class="text-base font-semibold text-text mt-8 mb-3">
                {{ $t('settings.privacy.resetTitle') }}
              </div>
              <p class="text-xs mb-3" :class="hasBoundEmail ? 'text-muted' : 'text-amber-700'">
                {{
                  hasBoundEmail
                    ? $t('settings.privacy.resetHint')
                    : $t('settings.privacy.resetNoEmailHint')
                }}
              </p>
              <div v-if="!hasBoundEmail" class="flex items-center gap-2">
                <a-button class="rounded-lg" @click="selectedTab = 'bindings'">
                  {{ $t('settings.privacy.bindEmailNow') }}
                </a-button>
              </div>
              <div v-else class="flex flex-wrap items-end gap-2">
                <a-button class="rounded-lg" :loading="privacySaving" @click="handleSendResetCode">
                  {{ $t('settings.privacy.sendResetCode') }}
                </a-button>
                <a-input
                  v-model="privacyForm.code"
                  class="max-w-[180px]"
                  :max-length="6"
                  :placeholder="$t('settings.privacy.resetCodePlaceholder')"
                />
                <a-input-password
                  v-model="privacyForm.new_pin"
                  class="max-w-[180px]"
                  :max-length="6"
                  :placeholder="$t('settings.privacy.newPinPlaceholder')"
                />
                <a-button class="rounded-lg" :loading="privacySaving" @click="handleResetPrivacy">
                  {{ $t('settings.privacy.resetBtn') }}
                </a-button>
              </div>
            </template>
          </a-spin>
        </template>

        <template v-else-if="selectedTab === 'appearance'">
          <div class="text-xl font-bold text-text mb-2">
            {{ $t('settings.appearance.title') }}
          </div>
          <div class="text-sm text-muted mb-6">
            {{ $t('settings.appearance.description') }}
          </div>

          <ThemePicker />

          <p class="mt-4 text-xs text-muted">
            {{ $t('settings.appearance.syncHint') }}
          </p>

          <!-- 生成内容水印：默认关闭（商业素材不应带「AI生成」角标） -->
          <div class="mt-8 pt-6 border-t border-border-c">
            <div class="flex items-start justify-between gap-4">
              <div class="flex flex-col gap-1">
                <div class="text-base font-semibold text-text">
                  {{ $t('settings.appearance.watermarkTitle') }}
                </div>
                <div class="text-xs text-muted">
                  {{ $t('settings.appearance.watermarkHint') }}
                </div>
              </div>
              <a-switch
                :model-value="aiWatermark"
                :loading="aiWatermarkLoading || aiWatermarkSaving"
                data-test="ai-watermark-switch"
                @change="(value: string | number | boolean) => toggleAiWatermark(Boolean(value))"
              />
            </div>
          </div>
        </template>

        <template v-else-if="selectedTab === 'language'">
          <div class="text-xl font-bold text-text mb-2">
            {{ $t('settings.language.title') }}
          </div>
          <div class="text-sm text-muted mb-6">
            {{ $t('settings.language.description') }}
          </div>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <button
              v-for="option in languageOptions"
              :key="option.value"
              type="button"
              class="rounded-xl border px-4 py-4 text-left transition-colors"
              :class="
                currentLocale === option.value
                  ? 'border-brand-soft bg-brand-soft text-brand-text'
                  : 'border-border-c bg-surface text-text hover:border-border-strong hover:bg-surface-2'
              "
              @click="handleLocaleChange(option.value)"
            >
              <div class="flex items-start justify-between gap-3">
                <div class="flex items-start gap-3">
                  <icon-language class="text-base" />
                  <div class="flex flex-col gap-1">
                    <div class="flex items-center gap-2">
                      <div class="text-base font-semibold">{{ option.label }}</div>
                      <a-tag v-if="option.isDefault" size="small" color="arcoblue">
                        {{ $t('settings.language.defaultTag') }}
                      </a-tag>
                    </div>
                    <div class="text-xs text-muted">{{ option.code }}</div>
                  </div>
                </div>
              </div>
            </button>
          </div>
        </template>

        <template v-else-if="selectedTab === 'myDevices'">
          <div class="text-xl font-bold text-text mb-2">{{ $t('devices.title') }}</div>
          <div class="text-sm text-muted mb-6">{{ $t('devices.subtitle') }}</div>
          <DeviceListPanel @use-device="handleUseDeviceFromSettings" />
          <div class="mt-4">
            <WebPushToggle />
          </div>
        </template>

        <template v-else-if="selectedTab === 'desktop'">
          <DesktopClientPanel />
        </template>

        <template v-else>
          <div class="flex items-start justify-between gap-4 mb-6 flex-wrap">
            <div>
              <div class="text-xl font-bold text-text mb-2">
                {{ $t('settings.devices.title') }}
              </div>
              <div class="text-sm text-muted">{{ $t('settings.devices.description') }}</div>
            </div>
            <div class="flex items-center gap-2">
              <a-button
                class="rounded-lg"
                :loading="devicePanelLoading"
                @click="handleRefreshSessions"
              >
                {{ $t('common.actions.refresh') }}
              </a-button>
              <a-button
                type="primary"
                status="danger"
                class="rounded-lg"
                :loading="revokeOthersLoading"
                :disabled="!sessionCapable || otherSessions.length === 0"
                @click="handleRevokeOthers"
              >
                {{ $t('settings.devices.revokeOthers') }}
              </a-button>
            </div>
          </div>

          <div
            v-if="!sessionCapable"
            class="rounded-xl border border-amber-100 bg-amber-50 px-4 py-3 text-sm text-amber-900 mb-5"
          >
            {{ $t('settings.devices.legacySessionCapableWarning') }}
          </div>

          <div
            v-if="currentLegacySession"
            class="rounded-xl border border-brand-soft bg-brand-soft px-4 py-3 text-sm text-brand-text mb-5"
          >
            {{ $t('settings.devices.currentLegacyWarning') }}
          </div>

          <div
            v-if="devicePanelError"
            class="rounded-xl border border-red-100 bg-red-50 px-4 py-3 text-sm text-red-900 mb-5"
          >
            {{ devicePanelError }}
          </div>

          <div
            v-if="latestUnusualLogin"
            class="rounded-xl border border-red-100 bg-red-50 px-4 py-3 text-sm text-red-900 mb-5"
          >
            {{
              $t('settings.devices.latestUnusualLoginAlert', {
                ip: formatIpLocation(latestUnusualLogin.ip, latestUnusualLogin.location),
                time:
                  formatTimestampLong(latestUnusualLogin.created_at) || $t('common.status.unknown'),
              })
            }}
          </div>

          <div class="text-base font-semibold text-text mb-3">
            {{ $t('settings.devices.onlineDevices') }}
          </div>

          <div
            v-if="!accountSessions.length"
            class="rounded-xl border border-dashed border-border-c px-6 py-10 text-center text-sm text-muted"
          >
            {{ devicePanelError || $t('settings.devices.noManageableDevices') }}
          </div>

          <div v-else class="flex flex-col gap-4">
            <div
              v-for="session in accountSessions"
              :key="session.id"
              class="rounded-xl border border-border-c bg-surface px-4 py-4"
            >
              <div class="flex items-start justify-between gap-4 flex-wrap">
                <div class="min-w-0">
                  <div class="flex items-center gap-2 flex-wrap">
                    <div class="text-base font-semibold text-text">
                      {{ session.device_name || $t('common.status.unknownDevice') }}
                    </div>
                    <a-tag :color="session.current ? 'arcoblue' : 'gray'">
                      {{
                        session.current
                          ? $t('settings.devices.currentDeviceTag')
                          : $t('settings.devices.onlineSessionTag')
                      }}
                    </a-tag>
                    <a-tag v-if="session.legacy" color="arcoblue">{{
                      $t('common.status.legacy')
                    }}</a-tag>
                  </div>
                  <div
                    v-if="buildSessionDeviceItems(session, t).length"
                    class="text-xs text-muted mt-1 flex flex-wrap gap-x-3 gap-y-1"
                  >
                    <span
                      v-for="detail in buildSessionDeviceItems(session, t)"
                      :key="detail.label"
                    >
                      {{ detail.label }}：{{ detail.value }}
                    </span>
                  </div>
                  <div class="text-sm text-muted mt-1">
                    {{ formatIpLocation(session.ip, session.location) }}
                  </div>
                  <div class="text-xs text-muted mt-2 break-all">
                    {{ session.user_agent || $t('common.status.unknown') }}
                  </div>
                </div>

                <a-button
                  v-if="!session.current"
                  status="danger"
                  class="rounded-lg shrink-0"
                  :loading="revokingSessionId === session.id"
                  @click="handleRevokeSessionItem(session)"
                >
                  {{ $t('settings.devices.revoke') }}
                </a-button>
              </div>

              <div class="grid grid-cols-1 md:grid-cols-3 gap-3 mt-4">
                <div
                  v-for="meta in buildSessionMetaItems(session, t)"
                  :key="meta.label"
                  class="rounded-lg bg-surface-2 px-3 py-3"
                >
                  <div class="text-xs text-muted mb-1">{{ meta.label }}</div>
                  <div class="text-sm text-text">{{ meta.value }}</div>
                </div>
              </div>
            </div>
          </div>

          <div class="text-base font-semibold text-text mt-8 mb-3">
            {{ $t('settings.devices.recentLoginHistory') }}
          </div>

          <div class="flex flex-col md:flex-row gap-3 mb-4 flex-wrap">
            <a-input-search
              v-model="historyFilters.search"
              allow-clear
              :placeholder="t('settings.devices.searchPlaceholder')"
              class="md:max-w-[320px]"
              @search="handleHistorySearch"
            />
            <a-select
              v-model:model-value="historyFilters.status"
              :options="historyStatusOptions"
              class="md:w-[180px]"
              @change="handleHistoryStatusChange"
            />
          </div>

          <div
            v-if="!loginHistory.length"
            class="rounded-xl border border-dashed border-border-c px-6 py-10 text-center text-sm text-muted"
          >
            {{ devicePanelError || $t('settings.devices.noLoginHistory') }}
          </div>

          <div v-else class="flex flex-col gap-3">
            <div
              v-for="history in loginHistory"
              :key="history.id"
              class="rounded-xl border border-border-c bg-surface px-4 py-4"
            >
              <div class="flex items-start justify-between gap-4 flex-wrap">
                <div class="min-w-0">
                  <div class="flex items-center gap-2 flex-wrap">
                    <div class="text-base font-semibold text-text">
                      {{ history.device_name || $t('common.status.unknownDevice') }}
                    </div>
                    <a-tag v-if="history.current" color="arcoblue">
                      {{ $t('settings.devices.currentDeviceTag') }}
                    </a-tag>
                    <a-tag v-if="history.legacy" color="arcoblue">{{
                      $t('common.status.legacy')
                    }}</a-tag>
                    <a-tag :color="getLoginHistoryStatusColor(history.status)">
                      {{ getLoginHistoryStatusText(history.status) }}
                    </a-tag>
                    <a-tag v-if="history.unusual_ip" color="red">
                      {{ $t('settings.devices.newIpTag') }}
                    </a-tag>
                  </div>
                  <div
                    v-if="buildSessionDeviceItems(history, t).length"
                    class="text-xs text-muted mt-1 flex flex-wrap gap-x-3 gap-y-1"
                  >
                    <span
                      v-for="detail in buildSessionDeviceItems(history, t)"
                      :key="detail.label"
                    >
                      {{ detail.label }}：{{ detail.value }}
                    </span>
                  </div>
                  <div class="text-sm text-muted mt-1">
                    {{ formatIpLocation(history.ip, history.location) }}
                  </div>
                  <div class="text-xs text-muted mt-2 break-all">
                    {{ history.user_agent || $t('common.status.unknown') }}
                  </div>
                </div>

                <div class="text-right text-xs text-muted shrink-0">
                  <div>
                    {{
                      $t('settings.devices.loginAt', {
                        time:
                          formatTimestampLong(history.created_at) || $t('common.status.noRecord'),
                      })
                    }}
                  </div>
                  <div class="mt-1">
                    {{
                      $t('settings.devices.lastActiveAt', {
                        time:
                          formatTimestampLong(history.last_active_at) ||
                          $t('common.status.noRecord'),
                      })
                    }}
                  </div>
                </div>
              </div>
            </div>
          </div>

          <div
            v-if="history_state.total > historyFilters.page_size"
            class="flex justify-center mt-5"
          >
            <AppPagination
              :current="historyFilters.current_page"
              :page-size="historyFilters.page_size"
              :total="historyTotal"
              @change="onHistoryPageChange"
              @page-size-change="onHistoryPageSizeChange"
            />
          </div>
        </template>
      </div>
    </div>
  </a-modal>
</template>

<style>
.settings-modal .arco-modal-body {
  overflow: hidden;
}

.settings-modal-content {
  scrollbar-width: none;
  -ms-overflow-style: none;
}

.settings-modal-content::-webkit-scrollbar {
  display: none;
}
</style>
