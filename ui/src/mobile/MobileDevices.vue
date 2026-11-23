<template>
  <div class="m-page">
    <MobileTopBar :title="t('mobile.devices.title')">
      <template #right>
        <button type="button" class="m-iconbtn" :aria-label="t('mobile.common.refresh')" @click="load">
          <icon-refresh />
        </button>
      </template>
    </MobileTopBar>

    <p v-if="loading" class="m-state">{{ t('mobile.common.loading') }}</p>

    <template v-else>
      <div
        v-for="device in devices"
        :key="device.device_id"
        class="m-device"
        :class="{ 'is-offline': isOffline(device) }"
      >
        <icon-computer class="m-device__icon" :class="{ 'is-online': !isOffline(device) }" />
        <div class="m-device__main">
          <div class="m-device__name">{{ device.name || device.device_id }}</div>
          <div class="m-device__sub">
            {{ desktopDeviceSummary(device, t) }} ·
            {{ isOffline(device) ? t('mobile.devices.offline') : t('mobile.devices.online') }}
            <template v-if="device.is_default"> · {{ t('mobile.devices.default') }}</template>
          </div>
        </div>
        <button
          v-if="hasSessions(device.device_id)"
          type="button"
          class="m-device__conv"
          @click="openDeviceSessions(device)"
        >
          {{ t('mobile.devices.sessions') }}
        </button>
        <span v-else class="m-device__empty">{{ t('mobile.devices.noSessions') }}</span>
      </div>

      <div v-if="!devices.length" class="m-empty">
        <icon-computer class="m-empty__icon" />
        <p class="m-empty__title">{{ t('mobile.devices.empty') }}</p>
        <p class="m-empty__hint">{{ t('mobile.devices.emptyHint') }}</p>
      </div>

      <div v-if="devices.length" class="m-note">{{ t('mobile.devices.rule') }}</div>
    </template>
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端设备列表：设备状态 + **会话入口**（直达该设备分区）。
 *
 * 「刚绑定但没用过」的设备不显示会话入口（与「我的 → 会话」板块规则一致）；
 * 是否有会话以位置聚合（placements）为准，保证与列表页计数同源。
 */
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { desktopDeviceSummary } from '@/shared/utils/platform-label'
import { listDesktopDevices } from '@/shared/services/desktop-device'
import type { DesktopDeviceItem } from '@/shared/services/desktop-device'
import { getConversationPlacements } from '@/shared/services/conversation'
import MobileTopBar from './components/MobileTopBar.vue'
import { useMobileShell } from './use-mobile-shell'

const { t } = useI18n()
const router = useRouter()
const { setPlace } = useMobileShell()

const devices = ref<DesktopDeviceItem[]>([])
const placementIds = ref<Set<string>>(new Set())
const loading = ref(false)

const isOffline = (device: DesktopDeviceItem) => device.status !== 'online'
const hasSessions = (deviceId: string) => placementIds.value.has(deviceId)

const load = async () => {
  loading.value = true
  try {
    const [deviceResp, placementResp] = await Promise.all([
      listDesktopDevices(),
      getConversationPlacements().catch(() => ({ data: [] })),
    ])
    devices.value = deviceResp.data || []
    placementIds.value = new Set(
      (placementResp.data || [])
        .filter((p) => p.type === 'device' && p.device_id)
        .map((p) => String(p.device_id)),
    )
  } catch {
    devices.value = []
  } finally {
    loading.value = false
  }
}

const openDeviceSessions = (device: DesktopDeviceItem) => {
  setPlace(device.device_id)
  void router.push({ path: '/m/chat', query: { place: device.device_id } })
}

onMounted(load)
</script>

<style scoped>

.m-device {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0 14px 8px;
  padding: 12px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  border-radius: var(--aicss-radius);
}
.m-device.is-offline { opacity: 0.62; }
.m-device__icon { font-size: 19px; color: var(--aicss-muted); flex: 0 0 auto; }
.m-device__icon.is-online { color: var(--aicss-accent-text); }
.m-device__main { flex: 1; min-width: 0; }
.m-device__name { color: var(--aicss-text); font-size: 14px; }
.m-device__sub { font-size: 11.5px; color: var(--aicss-muted); }
.m-device__conv {
  appearance: none;
  font: inherit;
  font-size: 12.5px;
  padding: 5px 14px;
  border-radius: 999px;
  border: 1px solid var(--aicss-accent);
  background: var(--aicss-accent);
  color: var(--color-white);
  cursor: pointer;
  flex: 0 0 auto;
}
.m-device__empty { font-size: 11.5px; color: var(--aicss-subtle); flex: 0 0 auto; }


</style>
