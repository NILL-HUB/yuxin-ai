<template>
  <Teleport to="body">
    <Transition name="pk-fade">
      <div v-if="visible" class="pk ios">
        <div class="pk__mask" @click="close" />
        <div class="pk__sheet" role="dialog" :aria-label="t('mobile.picker.title')">
          <h3 class="pk__title">{{ t('mobile.picker.title') }}</h3>
          <p class="pk__sub">{{ t('mobile.picker.subtitle') }}</p>

          <button type="button" class="pk__item" @click="choose('cloud', '')">
            <span class="pk__ico is-cloud"><icon-message /></span>
            <span class="pk__main">
              <span class="pk__name">{{ t('mobile.place.cloud') }}</span>
              <span class="pk__hint">{{ t('mobile.picker.cloudHint') }}</span>
            </span>
            <icon-right class="pk__chev" />
          </button>

          <p v-if="loading" class="pk__state">{{ t('mobile.common.loading') }}</p>

          <button
            v-for="device in devices"
            :key="device.device_id"
            type="button"
            class="pk__item"
            :class="{ 'is-dim': device.status !== 'online' }"
            :disabled="device.status === 'revoked'"
            @click="choose('device', device.device_id)"
          >
            <span class="pk__ico"><icon-computer /></span>
            <span class="pk__main">
              <span class="pk__name">{{ device.name || device.device_id }}</span>
              <span class="pk__hint">
                {{ desktopDeviceSummary(device, t) }} ·
                {{ device.status === 'online' ? t('mobile.devices.online') : t('mobile.devices.offline') }}
              </span>
            </span>
            <icon-right class="pk__chev" />
          </button>

          <p v-if="!loading && !devices.length" class="pk__state">
            {{ t('mobile.picker.noDevices') }}
          </p>

          <button type="button" class="pk__cancel" @click="close">
            {{ t('common.actions.cancel') }}
          </button>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
/**
 * 执行环境选择器（新建会话的第一步）：云端 / 某台设备。
 *
 * 会话列表与会话内右上角的「新建会话」共用本组件（单一入口）；
 * 选定后由调用方进入 `/m/session/new?device_id=…`（云端传空串=不绑设备）。
 * 设备列表取全部已绑定设备（含离线，标注状态；已吊销不可选）。
 */
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { desktopDeviceSummary } from '@/shared/utils/platform-label'
import { listDesktopDevices } from '@/shared/services/desktop-device'
import type { DesktopDeviceItem } from '@/shared/services/desktop-device'

const props = defineProps<{ visible: boolean }>()
const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
  (e: 'select', payload: { type: 'cloud' | 'device'; deviceId: string }): void
}>()

const { t } = useI18n()
const devices = ref<DesktopDeviceItem[]>([])
const loading = ref(false)

const close = () => emit('update:visible', false)

const choose = (type: 'cloud' | 'device', deviceId: string) => {
  emit('select', { type, deviceId })
  close()
}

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

watch(
  () => props.visible,
  (open) => {
    if (open) void loadDevices()
  },
)
</script>

<style scoped>
.pk {
  position: fixed;
  inset: 0;
  z-index: 1000;
  display: flex;
  align-items: flex-end;
}
.pk__mask {
  position: absolute;
  inset: 0;
  background: var(--color-mask-bg);
}
.pk__sheet {
  background: var(--ios-card);
  border-radius: 16px 16px 0 0;
  box-shadow: 0 -8px 32px rgba(0, 0, 0, 0.16);
  position: relative;
  width: 100%;
  background: var(--aicss-surface);
  border-top-left-radius: 20px;
  border-top-right-radius: 20px;
  border-top: 1px solid var(--aicss-border);
  padding: 16px 12px calc(14px + env(safe-area-inset-bottom, 0));
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 76vh;
  overflow-y: auto;
}
.pk__title {
  margin: 0;
  font-size: 16px;
  font-weight: 500;
  color: var(--aicss-text);
  padding: 0 4px;
}
.pk__sub {
  margin: -4px 0 6px;
  padding: 0 4px;
  font-size: 12px;
  color: var(--aicss-muted);
}
.pk__item {
  border-radius: 12px;
  transition: background-color 0.15s ease, transform 0.15s var(--ios-ease-spring);
  appearance: none;
  font: inherit;
  text-align: left;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 12px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-bg);
  border-radius: 14px;
  color: var(--aicss-text-2);
  cursor: pointer;
  width: 100%;
}
.pk__item.is-dim { opacity: 0.6; }
.pk__item:disabled { opacity: 0.4; cursor: not-allowed; }
.pk__ico {
  width: 34px;
  height: 34px;
  border-radius: 999px;
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--aicss-surface-2);
  border: 1px solid var(--aicss-border);
  color: var(--aicss-text-2);
}
.pk__ico.is-cloud {
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
  border-color: transparent;
}
.pk__main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.pk__name { color: var(--aicss-text); font-size: 14px; }
.pk__hint { font-size: 11.5px; color: var(--aicss-muted); }
.pk__chev { color: var(--aicss-subtle); flex: 0 0 auto; }
.pk__state {
  margin: 4px 0;
  padding: 0 4px;
  font-size: 12px;
  color: var(--aicss-muted);
}
.pk__cancel {
  appearance: none;
  font: inherit;
  margin-top: 4px;
  padding: 11px;
  border: 1px solid var(--aicss-border-strong);
  background: var(--aicss-bg);
  color: var(--aicss-text-2);
  border-radius: 999px;
  cursor: pointer;
}

.pk-fade-enter-active,
.pk-fade-leave-active { transition: opacity 0.18s ease; }
.pk-fade-enter-from,
.pk-fade-leave-to { opacity: 0; }
</style>
