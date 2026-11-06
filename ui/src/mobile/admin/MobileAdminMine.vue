<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import { adminLogout } from '@/shared/services/admin-auth'
import { useAdminStore } from '@/shared/stores/admin'
import ThemePicker from '@/shared/components/ThemePicker.vue'
import { getErrorMessage } from '@/shared/utils/error'

const { t } = useI18n()
const router = useRouter()
const adminStore = useAdminStore()
const loggingOut = ref(false)

const displayName = computed(
  () => adminStore.admin.name || adminStore.admin.username || adminStore.admin.email || '-',
)

const handleLogout = async () => {
  loggingOut.value = true
  try {
    await adminLogout()
    await router.replace('/admin/login')
  } catch (err) {
    Message.error(getErrorMessage(err, t('admin.workspace.common.retry')))
  } finally {
    loggingOut.value = false
  }
}
</script>

<template>
  <div class="mm-page">
    <header class="mm-head">
      <span class="mm-avatar">{{ displayName.slice(0, 1) }}</span>
      <div>
        <h1>{{ displayName }}</h1>
        <p>{{ adminStore.admin.email || adminStore.admin.username }}</p>
      </div>
    </header>

    <section class="mm-panel">
      <p class="mm-label">{{ t('admin.workspace.mobile.theme') }}</p>
      <ThemePicker scope="admin" variant="grid" />
    </section>

    <section class="mm-panel">
      <p class="mm-label">{{ t('admin.workspace.nav.capabilities') }}</p>
      <button class="mm-link" @click="router.push('/admin/workspace/capabilities')">
        {{ t('admin.workspace.capabilities.title') }} ›
      </button>
      <button class="mm-link" @click="router.push('/admin/workspace/runs')">
        {{ t('admin.workspace.runs.title') }} ›
      </button>
    </section>

    <button class="mm-logout" :disabled="loggingOut" @click="handleLogout">
      {{ t('admin.workspace.mobile.logout') }}
    </button>
  </div>
</template>

<style scoped>
.mm-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 20px 14px 28px;
}

.mm-head {
  display: flex;
  align-items: center;
  gap: 12px;
}

.mm-avatar {
  width: 52px;
  height: 52px;
  border-radius: 16px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--color-fill-3);
  color: var(--color-text-1);
  font-size: 20px;
  font-weight: 700;
}

.mm-head h1 {
  margin: 0;
  font-size: 20px;
  color: var(--color-text-1);
}

.mm-head p {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--color-text-3);
}

.mm-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--color-border-2);
  border-radius: 12px;
  background: var(--color-bg-2);
}

.mm-label {
  margin: 0;
  font-size: 12px;
  color: var(--color-text-3);
}

.mm-link {
  border: none;
  border-bottom: 1px solid var(--color-border-1);
  background: transparent;
  color: var(--color-text-1);
  text-align: left;
  padding: 9px 0;
  font-size: 13px;
}

.mm-link:last-child {
  border-bottom: none;
}

.mm-logout {
  height: 40px;
  border: 1px solid var(--color-danger-light-3);
  border-radius: 10px;
  background: var(--color-danger-light-1);
  color: var(--color-danger-6);
  font-size: 14px;
}
</style>
