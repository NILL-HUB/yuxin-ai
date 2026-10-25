<script setup lang="ts">
import { ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { verifyPrivacyPin } from '@/shared/services/privacy'
import { setPrivacyUnlock } from '@/shared/stores/privacy'
import { getErrorMessage } from '@/shared/utils/error'
import type { PrivacyScope } from '@/shared/models/privacy'

const props = withDefaults(
  defineProps<{
    visible: boolean
    scope?: PrivacyScope
  }>(),
  { scope: 'secret_reveal' },
)

const emit = defineEmits<{
  (event: 'update:visible', value: boolean): void
  (event: 'unlocked'): void
}>()

const { t } = useI18n()
const pin = ref('')
const loading = ref(false)
const error = ref('')

watch(
  () => props.visible,
  (visible) => {
    if (visible) {
      pin.value = ''
      error.value = ''
    }
  },
)

const close = () => emit('update:visible', false)

const handleVerify = async () => {
  const value = pin.value.trim()
  if (!/^\d{6}$/.test(value)) {
    error.value = t('common.privacyDialog.pinInvalid')
    return
  }
  loading.value = true
  error.value = ''
  try {
    const result = await verifyPrivacyPin(value, props.scope)
    setPrivacyUnlock(props.scope, result.token, result.expires_at)
    Message.success(t('common.privacyDialog.success'))
    emit('unlocked')
    close()
  } catch (err) {
    error.value = getErrorMessage(err, t('common.privacyDialog.failed'))
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <a-modal
    :visible="visible"
    :title="t('common.privacyDialog.title')"
    :footer="false"
    :width="420"
    modal-class="privacy-pin-dialog"
    @cancel="close"
  >
    <p class="text-sm text-muted">{{ t('common.privacyDialog.description') }}</p>
    <div class="mt-4">
      <a-input-password
        v-model="pin"
        :max-length="6"
        size="large"
        allow-clear
        :placeholder="t('common.privacyDialog.pinPlaceholder')"
        @press-enter="handleVerify"
      />
      <p v-if="error" class="mt-2 text-xs text-red-600">{{ error }}</p>
    </div>
    <div class="mt-5 flex justify-end gap-2">
      <a-button class="rounded-lg" :disabled="loading" @click="close">
        {{ t('common.actions.cancel') }}
      </a-button>
      <a-button type="primary" class="rounded-lg" :loading="loading" @click="handleVerify">
        {{ t('common.privacyDialog.verify') }}
      </a-button>
    </div>
  </a-modal>
</template>
