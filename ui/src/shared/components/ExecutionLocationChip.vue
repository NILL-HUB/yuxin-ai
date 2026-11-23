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
import { desktopDeviceSummary } from '@/shared/utils/platform-label'
import type { DesktopDeviceItem } from '@/shared/services/desktop-device'

type ExecutionScope = 'cloud' | 'device'

const props = withDefaults(
  defineProps<{
    scope: ExecutionScope
    deviceId: string
    disabled?: boolean
    /** button=完整面板的描边按钮；chip=组件底部的紧凑胶囊 */
    variant?: 'button' | 'chip'
    /** 当前这台机器（桌面客户端）的设备 id：命中时显示 localLabel（「我的电脑」） */
    localDeviceId?: string
    localLabel?: string
  }>(),
  { disabled: false, variant: 'button', localDeviceId: '', localLabel: '' },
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
  if (props.localLabel && props.deviceId && props.deviceId === props.localDeviceId) {
    return props.localLabel
  }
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

const isLocalDevice = (device: DesktopDeviceItem) =>
  !!props.localDeviceId && device.device_id === props.localDeviceId

const deviceLabel = (device: DesktopDeviceItem) =>
  isLocalDevice(device) && props.localLabel ? props.localLabel : device.name || device.device_id

// 本机排最前：设备列表里可能有重装留下的同名历史设备，先保证「这台机器」一眼可见
const sortedDevices = computed(() =>
  [...devices.value].sort((left, right) => {
    const leftLocal = isLocalDevice(left) ? 0 : 1
    const rightLocal = isLocalDevice(right) ? 0 : 1
    if (leftLocal !== rightLocal) return leftLocal - rightLocal
    const leftDefault = left.is_default ? 0 : 1
    const rightDefault = right.is_default ? 0 : 1
    if (leftDefault !== rightDefault) return leftDefault - rightDefault
    return String(left.name || '').localeCompare(String(right.name || ''))
  }),
)

const statusLabel = (status: string) =>
  status === 'online'
    ? t('home.execution.online')
    : t('home.execution.offline')
</script>

<template>
  <div class="exec-location">
    <AppButton
      v-if="variant === 'button'"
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
    <button
      v-else
      type="button"
      class="exec-location__chip"
      :disabled="disabled"
      :title="disabled ? t('home.execution.streamingDisabled') : t('home.execution.title')"
      data-test="execution-location-chip"
      @click="open"
    >
      <icon-cloud v-if="scope === 'cloud'" />
      <icon-computer v-else />
      <span class="exec-location__chip-label">{{ currentLabel }}</span>
    </button>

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
          v-for="device in sortedDevices"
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
              {{ deviceLabel(device) }}
              <AppTag v-if="isLocalDevice(device)" variant="neutral">
                {{ t('home.execution.thisDevice') }}
              </AppTag>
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
                  platform: desktopDeviceSummary(device, t),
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
.exec-location__chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 19px;
  padding: 0 7px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent);
  font-size: 11px;
  line-height: 1;
  cursor: pointer;
}
.exec-location__chip:hover {
  border-color: var(--aicss-accent);
}
.exec-location__chip:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.exec-location__chip-label {
  max-width: 96px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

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
