<template>
  <div class="wlg">
    <div class="wlg-card">
      <div class="wlg-title">
        {{ mode === 'login' ? t('widget.login.title') : t('widget.login.registerTitle') }}
      </div>
      <div class="wlg-desc">
        {{ mode === 'login' ? t('widget.login.desc') : t('widget.login.registerDesc') }}
      </div>

      <!-- 登录 -->
      <template v-if="mode === 'login'">
        <template v-if="!challenge">
          <label class="wlg-field">
            <span class="wlg-label">{{ t('widget.login.identifier') }}</span>
            <input
              v-model="identifier"
              class="wlg-input"
              autocomplete="username"
              :placeholder="t('widget.login.identifierPlaceholder')"
              @keyup.enter="submit"
            />
          </label>
          <label class="wlg-field">
            <span class="wlg-label">{{ t('widget.login.password') }}</span>
            <input
              v-model="password"
              type="password"
              class="wlg-input"
              autocomplete="current-password"
              :placeholder="t('widget.login.passwordPlaceholder')"
              @keyup.enter="submit"
            />
          </label>
          <label class="wlg-remember">
            <input v-model="remember" type="checkbox" />
            <span>{{ t('widget.login.remember') }}</span>
          </label>
          <button type="button" class="wlg-btn" :disabled="passwordLoading" @click="submit">
            {{ passwordLoading ? t('widget.login.submitting') : t('widget.login.action') }}
          </button>
        </template>

        <template v-else>
          <div class="wlg-challenge">
            {{ t('widget.login.challengeDesc', { email: challenge.email || '—' }) }}
          </div>
          <label class="wlg-field">
            <span class="wlg-label">{{ t('widget.login.code') }}</span>
            <input
              v-model="code"
              class="wlg-input"
              inputmode="numeric"
              :placeholder="t('widget.login.codePlaceholder')"
              @keyup.enter="verify"
            />
          </label>
          <div class="wlg-actions">
            <button type="button" class="wlg-btn ghost" :disabled="countdown > 0 || sendingCode" @click="sendChallengeCode">
              {{ countdown > 0 ? t('widget.login.resendIn', { n: countdown }) : t('widget.login.sendCode') }}
            </button>
            <button type="button" class="wlg-btn" :disabled="verifyLoading" @click="verify">
              {{ verifyLoading ? t('widget.login.submitting') : t('widget.login.verify') }}
            </button>
          </div>
        </template>
      </template>

      <!-- 注册：注册成功即登录，留在组件态（复用同一套凭证落库与账号拉取） -->
      <template v-else>
        <label class="wlg-field">
          <span class="wlg-label">{{ t('widget.login.username') }}</span>
          <input
            v-model="registerForm.username"
            class="wlg-input"
            autocomplete="username"
            :placeholder="t('widget.login.usernamePlaceholder')"
            @keyup.enter="submitRegister"
          />
        </label>
        <label class="wlg-field">
          <span class="wlg-label">{{ t('widget.login.password') }}</span>
          <input
            v-model="registerForm.password"
            type="password"
            class="wlg-input"
            autocomplete="new-password"
            :placeholder="t('widget.login.passwordRulePlaceholder')"
            @keyup.enter="submitRegister"
          />
        </label>
        <label class="wlg-field">
          <span class="wlg-label">{{ inviteLabel }}</span>
          <input
            v-model="registerForm.inviteCode"
            class="wlg-input"
            :placeholder="invitePlaceholder"
            @keyup.enter="submitRegister"
          />
        </label>
        <label class="wlg-remember">
          <input v-model="remember" type="checkbox" />
          <span>{{ t('widget.login.remember') }}</span>
        </label>
        <button type="button" class="wlg-btn" :disabled="registerLoading" @click="submitRegister">
          {{ registerLoading ? t('widget.login.registerSubmitting') : t('widget.login.registerAction') }}
        </button>
      </template>

      <p v-if="error" class="wlg-error">{{ error }}</p>

      <button type="button" class="wlg-link" @click="toggleMode">
        {{ mode === 'login' ? t('widget.login.toRegister') : t('widget.login.toLogin') }}
      </button>
      <button type="button" class="wlg-link" @click="emit('fullLogin')">
        {{ t('widget.login.fullPanel') }}
      </button>
      <ClientDownloadButton variant="link" />
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 组件内登录 / 注册：账号密码 + 新环境邮箱验证码；注册走「直注」（注册成功即登录）。
 * 注册成功与登录成功复用同一 `finalize`（凭证落库 + 拉账号 + emit loggedIn），
 * 全程留在组件态、不跳完整面板。用户名/密码校验收敛在 auth-validation / password-policy。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { getLoginMethods, sendCode } from '@/shared/services/auth'
import { getCurrentUser } from '@/shared/services/account'
import {
  useDirectRegister,
  usePasswordLogin,
  useVerifyLoginChallenge,
} from '@/shared/hooks/use-auth'
import { useCredentialStore } from '@/shared/stores/credential'
import { useAccountStore } from '@/shared/stores/account'
import type { LoginAuthorizationData } from '@/shared/models/auth'
import { getErrorMessage } from '@/shared/utils/error'
import { isPasswordValid } from '@/shared/utils/password-policy'
import { isUsernameValid } from '@/shared/utils/auth-validation'
import ClientDownloadButton from '@/shared/components/ClientDownloadButton.vue'

const emit = defineEmits<{ (event: 'loggedIn'): void; (event: 'fullLogin'): void }>()

const { t } = useI18n()
const credentialStore = useCredentialStore()
const accountStore = useAccountStore()

const { loading: passwordLoading, authorization, handlePasswordLogin } = usePasswordLogin()
const {
  loading: verifyLoading,
  authorization: verifyAuthorization,
  handleVerifyLoginChallenge,
} = useVerifyLoginChallenge()
const {
  loading: registerLoading,
  authorization: registerAuthorization,
  handleDirectRegister,
} = useDirectRegister()

const REMEMBER_KEY = 'login_credentials'

type LoginMode = 'login' | 'register'

const mode = ref<LoginMode>('login')
const identifier = ref('')
const password = ref('')
const remember = ref(true)
const error = ref('')
const code = ref('')
const sendingCode = ref(false)
const countdown = ref(0)
const challenge = ref<{ id: string; email: string } | null>(null)
const registerForm = ref({ username: '', password: '', inviteCode: '' })
/** 分销开启时邀请码必填：由 /auth/login-methods 驱动，避免组件态仍显示「选填」。 */
const inviteRequired = ref(false)
const inviteLabel = computed(() =>
  inviteRequired.value ? t('widget.login.inviteCodeRequired') : t('widget.login.inviteCode'),
)
const invitePlaceholder = computed(() =>
  inviteRequired.value
    ? t('widget.login.inviteCodePlaceholderRequired')
    : t('widget.login.inviteCodePlaceholder'),
)

let timer: number | null = null

const startCountdown = () => {
  countdown.value = 60
  if (timer) window.clearInterval(timer)
  timer = window.setInterval(() => {
    countdown.value -= 1
    if (countdown.value <= 0 && timer) {
      window.clearInterval(timer)
      timer = null
    }
  }, 1000)
}

/**
 * 登录/注册共用的成功后处理：写凭证 → 记住账号（注册传入注册时的账号密码）→
 * 拉一次账号资料 → 通知组件壳进入已登录态。
 */
const finalize = async (
  result: LoginAuthorizationData,
  credentials?: { identifier: string; password: string },
) => {
  credentialStore.update({
    access_token: String(result.access_token || ''),
    expire_at: Number(result.expire_at || 0),
  })
  const remembered = credentials || {
    identifier: identifier.value.trim(),
    password: password.value,
  }
  if (remember.value) {
    localStorage.setItem(REMEMBER_KEY, JSON.stringify(remembered))
  } else {
    localStorage.removeItem(REMEMBER_KEY)
  }
  try {
    const resp = await getCurrentUser()
    if (resp.data) accountStore.update(resp.data as never)
  } catch {
    /* 资料拉取失败不阻断登录 */
  }
  emit('loggedIn')
}

const toggleMode = () => {
  error.value = ''
  mode.value = mode.value === 'login' ? 'register' : 'login'
}

const submit = async () => {
  error.value = ''
  if (!identifier.value.trim() || !password.value) {
    error.value = t('widget.login.required')
    return
  }
  try {
    await handlePasswordLogin(identifier.value.trim(), password.value)
    const result = authorization.value
    if (result.challenge_required) {
      challenge.value = {
        id: String(result.challenge_id || ''),
        email: String(result.masked_email || ''),
      }
      await sendChallengeCode()
      return
    }
    await finalize(result)
  } catch (err) {
    error.value = getErrorMessage(err, t('widget.login.failed'))
  }
}

const submitRegister = async () => {
  error.value = ''
  const username = registerForm.value.username.trim()
  const passwordValue = registerForm.value.password
  if (!isUsernameValid(username)) {
    error.value = t('widget.login.usernameInvalid')
    return
  }
  if (!isPasswordValid(passwordValue)) {
    error.value = t('widget.login.passwordInvalid')
    return
  }
  if (inviteRequired.value && !registerForm.value.inviteCode.trim()) {
    error.value = t('widget.login.inviteCodeMissing')
    return
  }
  try {
    await handleDirectRegister(username, passwordValue, registerForm.value.inviteCode.trim())
    await finalize(registerAuthorization.value, { identifier: username, password: passwordValue })
  } catch (err) {
    error.value = getErrorMessage(err, t('widget.login.registerFailed'))
  }
}

const sendChallengeCode = async () => {
  if (!challenge.value || countdown.value > 0 || sendingCode.value) return
  sendingCode.value = true
  try {
    await sendCode({
      scene: 'login_challenge',
      challenge_id: challenge.value.id,
      channel: 'email',
    })
    startCountdown()
  } catch (err) {
    error.value = getErrorMessage(err, t('widget.login.sendCodeFailed'))
  } finally {
    sendingCode.value = false
  }
}

const verify = async () => {
  error.value = ''
  if (!challenge.value || !code.value.trim()) {
    error.value = t('widget.login.codeRequired')
    return
  }
  try {
    await handleVerifyLoginChallenge(challenge.value.id, code.value.trim(), 'email')
    await finalize(verifyAuthorization.value)
  } catch (err) {
    error.value = getErrorMessage(err, t('widget.login.challengeFailed'))
  }
}

onMounted(() => {
  try {
    const saved = JSON.parse(localStorage.getItem(REMEMBER_KEY) || 'null') as
      | { identifier?: string; password?: string }
      | null
    if (saved?.identifier) identifier.value = saved.identifier
    if (saved?.password) password.value = saved.password
  } catch {
    /* 忽略损坏的记住密码数据 */
  }
  void (async () => {
    try {
      const resp = await getLoginMethods()
      inviteRequired.value = Boolean(resp.data?.invite_required)
    } catch {
      /* 读不到登录方式时按可选展示；提交仍由后端把关 */
    }
  })()
})

onUnmounted(() => {
  if (timer) window.clearInterval(timer)
})
</script>

<style scoped>
.wlg {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 18px;
}
.wlg-card {
  width: 100%;
  max-width: 380px;
  border-radius: 18px;
  border: 1px solid var(--aicss-border);
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
  box-shadow: 0 16px 40px rgba(0, 0, 0, 0.12);
  padding: 20px;
}
.wlg-title {
  font-size: 16px;
  font-weight: 800;
  color: var(--aicss-text);
}
.wlg-desc {
  margin-top: 5px;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--aicss-muted);
}
.wlg-field {
  display: block;
  margin-top: 14px;
}
.wlg-label {
  display: block;
  margin-bottom: 6px;
  font-size: 11px;
  font-weight: 700;
  color: var(--aicss-text-2);
}
.wlg-input {
  width: 100%;
  height: 40px;
  border-radius: 11px;
  border: 1px solid var(--aicss-border-strong);
  background: color-mix(in srgb, var(--aicss-surface-2) calc(100% * var(--wv-bg-fill, 1)), transparent);
  color: var(--aicss-text);
  padding: 0 12px;
  font: inherit;
  font-size: 13px;
  outline: none;
}
.wlg-input:focus {
  border-color: var(--aicss-accent);
}
.wlg-remember {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-top: 12px;
  font-size: 11.5px;
  color: var(--aicss-muted);
  cursor: pointer;
}
.wlg-btn {
  width: 100%;
  margin-top: 16px;
  height: 40px;
  border-radius: 11px;
  border: 0;
  background: var(--aicss-accent);
  color: var(--color-white);
  font: inherit;
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
}
.wlg-btn:disabled {
  opacity: 0.5;
  cursor: default;
}
.wlg-actions {
  display: flex;
  gap: 10px;
}
.wlg-actions .wlg-btn {
  flex: 1;
  margin-top: 16px;
}
.wlg-btn.ghost {
  background: color-mix(in srgb, var(--aicss-surface-2) calc(100% * var(--wv-bg-fill, 1)), transparent);
  color: var(--aicss-text-2);
  border: 1px solid var(--aicss-border-strong);
}
.wlg-challenge {
  margin-top: 14px;
  padding: 10px 12px;
  border-radius: 10px;
  background: color-mix(in srgb, var(--aicss-accent-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--aicss-text-2);
}
.wlg-error {
  margin: 10px 0 0;
  font-size: 11.5px;
  color: var(--aicss-danger);
}
.wlg-link {
  display: block;
  margin: 14px auto 0;
  border: 0;
  background: transparent;
  color: var(--aicss-muted);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
  text-decoration: underline;
}
</style>
