<script setup lang="ts">
/**
 * 会话执行位置标识/切换器：云端 或 指定桌面设备。
 *
 * 设计约束（2026-11-01）：
 * - Web/手机未选择设备 = 云端；桌面客户端默认本机；
 * - 用户显式选择后才写 conversation.desktop_device_id；
 * - 组件只负责选择，不决定执行策略（后端 ExecutionTarget 是唯一权威）。
 */
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import AppButton from '@/shared/components/AppButton.vue'
import AppModal from '@/shared/components/AppModal.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { listDesktopDevices } from '@/shared/services/desktop-device'
import type { DesktopDeviceItem } from '@/shared/services/desktop-device'

type ExecutionScope = 'cloud' | 'device'

const props = withDefaults(
  defineProps<{
    scope: ExecutionScope
    deviceId: string
    disabled?: boolean
  }>(),
  { disabled: false },
)

const emit = defineEmits<{
  (
    e: 'select',
    payload: { scope: ExecutionScope; deviceId: string },
  ): void
}>()

const { t } = useI18n()
const visible = ref(false)
const loading = ref(false)
const devices = ref<DesktopDeviceItem[]>([])

const currentDevice = computed(() =>
  devices.value.find((item) => item.device_id === props.deviceId),
)

const currentLabel = computed(() => {
  if (props.scope === 'cloud') return t('home.execution.cloud')
  return currentDevice.value?.name || t('home.execution.unknownDevice')
})

const loadDevices = async () => {
  loading.value = true
  try {
    const resp = await listDesktopDevices()
    devices.value = resp.data || []
  } catch {
    devices.value = []
  } finally {
    loading.value = false
  }
}

const open = () => {
  if (props.disabled) return
  visible.value = true
}

const choose = (scope: ExecutionScope, deviceId: string) => {
  emit('select', { scope, deviceId })
  visible.value = false
}

watch(
  () => props.deviceId,
  () => {
    if (props.scope === 'device' && !currentDevice.value && !loading.value) {
      void loadDevices()
    }
  },
  { immediate: true },
)

watch(visible, (isOpen) => {
  if (isOpen) void loadDevices()
})

const statusLabel = (status: string) =>
  status === 'online'
    ? t('home.execution.online')
    : t('home.execution.offline')
</script>

<template>
  <div class="exec-location">
    <AppButton
      variant="outline"
      size="small"
      :disabled="disabled"
      :title="disabled ? t('home.execution.streamingDisabled') : ''"
      @click="open"
    >
      <template #icon>
        <icon-cloud v-if="scope === 'cloud'" />
        <icon-computer v-else />
      </template>
      {{ currentLabel }}
    </AppButton>

    <AppModal
      :visible="visible"
      :title="t('home.execution.title')"
      hide-footer
      width="420"
      @update:visible="visible = $event"
    >
      <p class="exec-location__hint">{{ t('home.execution.switchHint') }}</p>

      <a-spin :loading="loading" class="w-full">
        <button
          type="button"
          class="exec-location__option"
          :class="{ 'is-current': scope === 'cloud' }"
          @click="choose('cloud', '')"
        >
          <span class="exec-location__icon"><icon-cloud /></span>
          <span class="exec-location__main">
            <span class="exec-location__name">
              {{ t('home.execution.cloud') }}
              <AppTag v-if="scope === 'cloud'" variant="brand">
                {{ t('home.execution.current') }}
              </AppTag>
            </span>
            <span class="exec-location__hint">
              {{ t('home.execution.cloudHint') }}
            </span>
          </span>
        </button>

        <button
          v-for="device in devices"
          :key="device.device_id"
          type="button"
          class="exec-location__option"
          :class="{ 'is-current': scope === 'device' && deviceId === device.device_id }"
          :disabled="device.status === 'revoked'"
          @click="choose('device', device.device_id)"
        >
          <span class="exec-location__icon"><icon-computer /></span>
          <span class="exec-location__main">
            <span class="exec-location__name">
              {{ device.name || device.device_id }}
              <AppTag
                v-if="scope === 'device' && deviceId === device.device_id"
                variant="brand"
              >
                {{ t('home.execution.current') }}
              </AppTag>
              <AppTag :variant="device.status === 'online' ? 'success' : 'warning'">
                {{ statusLabel(device.status) }}
              </AppTag>
            </span>
            <span class="exec-location__hint">
              {{
                t('home.execution.deviceHint', {
                  platform: device.platform || '-',
                })
              }}
            </span>
          </span>
        </button>

        <p v-if="!loading && devices.length === 0" class="exec-location__empty">
          {{ t('home.execution.noDevices') }}
        </p>
      </a-spin>
    </AppModal>
  </div>
</template>

<style scoped>
.exec-location__hint {
  margin: 0;
  color: var(--aicss-muted);
  font-size: 12px;
  line-height: 1.5;
}
.exec-location__option {
  appearance: none;
  width: 100%;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px;
  margin-top: 8px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface);
  color: var(--aicss-text);
  text-align: left;
  cursor: pointer;
}
.exec-location__option:hover {
  border-color: var(--aicss-accent);
}
.exec-location__option.is-current {
  border-color: var(--aicss-accent);
  background: var(--aicss-accent-soft);
}
.exec-location__option:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.exec-location__icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  flex: 0 0 28px;
  border-radius: 50%;
  background: var(--aicss-bg-subtle);
  color: var(--aicss-accent);
}
.exec-location__main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.exec-location__name {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 14px;
  font-weight: 500;
}
.exec-location__empty {
  margin: 10px 0 0;
  color: var(--aicss-muted);
  font-size: 12px;
  line-height: 1.5;
}
</style>
