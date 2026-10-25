<template>
  <div class="m-page">
    <header class="m-page__head">
      <button
        v-if="nav === 'drawer'"
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.shell.openNav')"
        @click="openDrawer?.()"
      >
        <icon-menu />
      </button>
      <h1 class="m-page__title">{{ t('mobile.devices.title') }}</h1>
      <button type="button" class="m-iconbtn" :aria-label="t('mobile.common.refresh')" @click="load">
        <icon-refresh />
      </button>
    </header>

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
            {{ device.platform || '-' }} ·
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
import { inject, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { listDesktopDevices } from '@/shared/services/desktop-device'
import type { DesktopDeviceItem } from '@/shared/services/desktop-device'
import { getConversationPlacements } from '@/shared/services/conversation'
import { MOBILE_SHELL_CONTEXT, useMobileShell } from './use-mobile-shell'

const { t } = useI18n()
const router = useRouter()
const context = inject(MOBILE_SHELL_CONTEXT, null)
const openDrawer = context?.openDrawer
const { nav, setPlace } = useMobileShell()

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
.m-page {
  min-height: 100%;
  display: flex;
  flex-direction: column;
  padding-bottom: 20px;
}
.m-page__head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px 6px;
}
.m-page__title { flex: 1; min-width: 0; font-size: 16px; font-weight: 500; margin: 0; padding-left: 2px; }
.m-iconbtn {
  appearance: none;
  border: 1px solid transparent;
  background: transparent;
  color: var(--aicss-text-2);
  width: 34px;
  height: 34px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex: 0 0 auto;
}
.m-iconbtn:hover { background: var(--aicss-surface-2); }
.m-state { padding: 24px 16px; color: var(--aicss-muted); text-align: center; }

.m-device {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0 12px 8px;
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
  color: #fff;
  cursor: pointer;
  flex: 0 0 auto;
}
.m-device__empty { font-size: 11.5px; color: var(--aicss-subtle); flex: 0 0 auto; }

.m-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 40px 24px 20px;
  text-align: center;
  color: var(--aicss-muted);
}
.m-empty__icon { font-size: 30px; color: var(--aicss-subtle); }
.m-empty__title { color: var(--aicss-text); margin: 6px 0 0; }
.m-empty__hint { font-size: 12px; margin: 0; line-height: 1.6; }

.m-note {
  font-size: 11.5px;
  color: var(--aicss-muted);
  margin: 6px 16px 0;
  line-height: 1.6;
}
</style>
