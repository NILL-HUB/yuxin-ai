<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import { adminLogin } from '@/shared/services/admin-auth'
import { getUserFacingErrorMessage } from '@/shared/utils/error'

const { t } = useI18n()
const router = useRouter()

const identifier = ref('')
const password = ref('')
const loading = ref(false)
const error = ref('')
const canSubmit = computed(
  () => identifier.value.trim().length > 0 && password.value.length > 0 && !loading.value,
)

const submit = async () => {
  if (!canSubmit.value) {
    error.value = t('admin.workspace.mobile.login.missing')
    return
  }
  loading.value = true
  error.value = ''
  try {
    await adminLogin(identifier.value.trim(), password.value)
    Message.success(t('login.loginSuccess'))
    await router.replace('/admin/m/overview')
  } catch (err) {
    error.value = getUserFacingErrorMessage(
      err,
      t('admin.workspace.mobile.login.failed'),
      t('login.networkError'),
    )
  } finally {
    loading.value = false
  }
}

const backToUser = () => {
  void router.replace('/auth/login')
}
</script>

<template>
  <div class="mal-page">
    <div class="mal-console">
      <header class="mal-head">
        <div class="mal-status">
          <span class="mal-dot" />
          <span>ADMIN REMOTE</span>
        </div>
        <h1>{{ t('admin.workspace.mobile.login.title') }}</h1>
        <p>{{ t('admin.workspace.mobile.login.subtitle') }}</p>
      </header>

      <form class="mal-form" @submit.prevent="submit">
        <label>
          <span>{{ t('admin.workspace.mobile.login.identifier') }}</span>
          <input
            v-model="identifier"
            type="text"
            autocomplete="username"
            :placeholder="t('admin.workspace.mobile.login.identifierPlaceholder')"
          />
        </label>
        <label>
          <span>{{ t('admin.workspace.mobile.login.password') }}</span>
          <input
            v-model="password"
            type="password"
            autocomplete="current-password"
            :placeholder="t('admin.workspace.mobile.login.passwordPlaceholder')"
          />
        </label>

        <p v-if="error" class="mal-error">{{ error }}</p>

        <button type="submit" class="mal-submit" :disabled="!canSubmit">
          {{ loading ? t('admin.workspace.mobile.login.submitting') : t('admin.workspace.mobile.login.submit') }}
        </button>
      </form>

      <button type="button" class="mal-back" @click="backToUser">
        ‹ {{ t('admin.workspace.mobile.login.backUser') }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.mal-page {
  min-height: 100dvh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px 16px;
  background:
    radial-gradient(circle at 20% 0%, var(--aicss-accent-soft), transparent 55%),
    var(--color-fill-1);
  box-sizing: border-box;
}

.mal-console {
  width: 100%;
  max-width: 420px;
  display: flex;
  flex-direction: column;
  gap: 20px;
  padding: 22px 18px 18px;
  border: 1px solid var(--color-border-2);
  border-radius: 18px;
  background: var(--color-bg-2);
  box-shadow: var(--aicss-shadow-elevated, 0 16px 40px rgba(0, 0, 0, 0.12));
}

.mal-head h1 {
  margin: 10px 0 0;
  font-size: 22px;
  line-height: 1.25;
  color: var(--color-text-1);
}

.mal-head p {
  margin: 6px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--color-text-3);
}

.mal-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 10px;
  letter-spacing: 0.12em;
  color: var(--aicss-accent);
  font-weight: 700;
}

.mal-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--aicss-accent);
  box-shadow: 0 0 0 3px var(--aicss-accent-soft);
}

.mal-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.mal-form label {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.mal-form label span {
  font-size: 12px;
  color: var(--color-text-3);
}

.mal-form input {
  height: 42px;
  padding: 0 12px;
  border: 1px solid var(--color-border-2);
  border-radius: 10px;
  background: var(--color-fill-1);
  color: var(--color-text-1);
  font-size: 14px;
  outline: none;
}

.mal-form input:focus {
  border-color: var(--aicss-accent);
  background: var(--color-bg-2);
}

.mal-error {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--aicss-danger-soft);
  color: var(--aicss-danger);
  font-size: 12px;
}

.mal-submit {
  height: 44px;
  margin-top: 2px;
  border: none;
  border-radius: 10px;
  background: var(--aicss-accent);
  color: var(--color-white);
  font-size: 14px;
  font-weight: 600;
}

.mal-submit:disabled {
  opacity: 0.55;
}

.mal-back {
  border: none;
  background: transparent;
  color: var(--color-text-3);
  font-size: 12px;
  align-self: flex-start;
  padding: 2px 0;
}
</style>
