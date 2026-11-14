<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppTag from '@/shared/components/AppTag.vue'
import {
  disableWebPush,
  enableWebPush,
  getStatus,
  isIos,
  isStandalone,
  isWebPushSubscribed,
  isWebPushSupported,
  pushBlockedReason,
  sendWebPushTest,
  type WebPushStatus,
} from '@/shared/services/web-push'

const { t } = useI18n()
const loading = ref(false)
const testing = ref(false)
const subscribed = ref(false)
const serverEnabled = ref(false)
const status = ref<WebPushStatus | null>(null)
const blocked = ref('')

const supported = computed(() => isWebPushSupported())
const activeCount = computed(
  () => (status.value?.subscriptions || []).filter((item) => item.active).length,
)
const hint = computed(() => {
  if (!supported.value) return t('settings.webPush.unsupported')
  if (blocked.value === 'ios_requires_standalone') return t('settings.webPush.iosStandaloneHint')
  if (blocked.value === 'permission_denied') return t('settings.webPush.permissionDenied')
  if (!serverEnabled.value) return t('settings.webPush.serverDisabled')
  return t('settings.webPush.hint')
})
const disabled = computed(
  () => loading.value || !supported.value || !serverEnabled.value || Boolean(blocked.value),
)

const refresh = async () => {
  blocked.value = pushBlockedReason()
  if (!supported.value) return
  try {
    const [server, isSubscribed] = await Promise.all([getStatus(), isWebPushSubscribed()])
    status.value = server
    serverEnabled.value = Boolean(server.enabled)
    subscribed.value = isSubscribed
  } catch (error) {
    // 未登录/接口不可用时保持关闭态
    serverEnabled.value = false
    subscribed.value = false
  }
}

const toggle = async (next: boolean) => {
  if (loading.value) return
  loading.value = true
  try {
    if (next) {
      await enableWebPush()
      Message.success(t('settings.webPush.enabled'))
    } else {
      await disableWebPush()
      Message.success(t('settings.webPush.disabled'))
    }
    await refresh()
  } catch (error) {
    const code = error instanceof Error ? error.message : String(error)
    if (code === 'permission_denied') {
      Message.error(t('settings.webPush.permissionDenied'))
    } else if (code === 'ios_requires_standalone') {
      Message.error(t('settings.webPush.iosStandaloneHint'))
    } else {
      Message.error(t('settings.webPush.failed'))
    }
  } finally {
    loading.value = false
  }
}

const onSwitch = (value: string | number | boolean) => {
  toggle(Boolean(value))
}

const onSendTest = async () => {
  testing.value = true
  try {
    const result = await sendWebPushTest()
    if (result.ok) {
      Message.success(t('settings.webPush.testSent'))
    } else if (result.skipped) {
      Message.warning(t('settings.webPush.testSkipped', { reason: result.reason || '' }))
    } else {
      Message.error(t('settings.webPush.testFailed'))
    }
  } catch (error) {
    Message.error(t('settings.webPush.testFailed'))
  } finally {
    testing.value = false
  }
}

onMounted(refresh)
</script>

<template>
  <div class="rounded-xl border border-border bg-surface-1 p-4">
    <div class="flex items-start justify-between gap-4">
      <div class="min-w-0">
        <div class="flex items-center gap-2">
          <span class="font-medium text-text">{{ t('settings.webPush.title') }}</span>
          <AppTag v-if="subscribed" variant="success">{{ t('settings.webPush.on') }}</AppTag>
          <AppTag v-else variant="neutral">{{ t('settings.webPush.off') }}</AppTag>
          <AppTag v-if="activeCount" variant="info">{{ activeCount }}</AppTag>
        </div>
        <p class="mt-1 text-sm text-muted">{{ hint }}</p>
        <p v-if="isIos() && !isStandalone()" class="mt-1 text-xs text-subtle">
          {{ t('settings.webPush.iosTip') }}
        </p>
        <div v-if="subscribed" class="mt-2">
          <AppButton variant="outline" size="small" :loading="testing" @click="onSendTest">
            {{ t('settings.webPush.sendTest') }}
          </AppButton>
        </div>
      </div>
      <a-switch
        :model-value="subscribed"
        :loading="loading"
        :disabled="disabled"
        @change="onSwitch"
      />
    </div>
  </div>
</template>
