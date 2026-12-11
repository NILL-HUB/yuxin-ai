<template>
  <div class="wd">
    <div class="wd-bar">
      <button type="button" class="wd-back" :aria-label="t('widget.devices.back')" @click="emit('back')">
        ←
      </button>
      <span class="wd-title">{{ t('widget.devices.title') }}</span>
      <button type="button" class="wd-refresh" :disabled="loading" @click="load">
        {{ t('widget.devices.refresh') }}
      </button>
    </div>

    <div class="wd-scroll">
      <p v-if="loading && !devices.length" class="wd-state">{{ t('mobile.common.loading') }}</p>
      <p v-else-if="error" class="wd-state is-error">{{ t('widget.devices.loadFailed') }}</p>

      <div v-for="device in devices" :key="device.device_id" class="wd-card">
        <div class="wd-main">
          <input
            v-if="editingId === device.device_id"
            v-model="editingName"
            class="wd-input"
            :placeholder="t('widget.devices.renamePlaceholder')"
            @keyup.enter="saveName(device)"
          />
          <div v-else class="wd-name">{{ device.name || device.device_id }}</div>
          <div class="wd-sub">
            {{ desktopDeviceSummary(device, t) }} · {{ statusLabel(device.status) }}
            <template v-if="device.is_default"> · {{ t('widget.devices.default') }}</template>
          </div>
        </div>

        <div class="wd-actions">
          <template v-if="editingId === device.device_id">
            <button type="button" class="wd-btn ghost" @click="cancelEdit">
              {{ t('widget.devices.cancel') }}
            </button>
            <button type="button" class="wd-btn main" :disabled="busyId === device.device_id" @click="saveName(device)">
              {{ t('widget.devices.save') }}
            </button>
          </template>
          <template v-else-if="device.status === 'revoked'">
            <!-- 已解绑行由后端默认不返回；若显式带出（排障/并发刷新），只读展示，不再给操作 -->
            <span class="wd-revoked">{{ t('widget.devices.revokedHint') }}</span>
          </template>
          <template v-else>
            <button type="button" class="wd-btn ghost" @click="startEdit(device)">
              {{ t('widget.devices.rename') }}
            </button>
            <button
              v-if="!device.is_default"
              type="button"
              class="wd-btn ghost"
              :disabled="busyId === device.device_id"
              @click="setDefault(device)"
            >
              {{ t('widget.devices.setDefault') }}
            </button>
            <button
              type="button"
              class="wd-btn danger"
              :disabled="busyId === device.device_id"
              @click="askUnbind(device)"
            >
              {{ t('widget.devices.unbind') }}
            </button>
          </template>
        </div>
      </div>

      <div v-if="!loading && !error && !devices.length" class="wd-empty">
        <p class="wd-empty-title">{{ t('widget.devices.empty') }}</p>
        <p class="wd-empty-hint">{{ t('widget.devices.emptyHint') }}</p>
      </div>
    </div>

    <AppConfirmModal
      :visible="Boolean(pendingUnbind)"
      :title="t('widget.devices.unbindTitle')"
      :message="t('widget.devices.unbindDesc')"
      :target="pendingUnbind?.name || pendingUnbind?.device_id || ''"
      :confirm-text="t('widget.devices.unbindConfirm')"
      :loading="unbinding"
      @update:visible="(value: boolean) => { if (!value) pendingUnbind = null }"
      @confirm="confirmUnbind"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * 组件 · 设备管理：列表 + 重命名 + 设为默认 + 解绑（二次确认）。
 * 全部在组件内完成，不再跳完整面板；会话仍按位置在「会话」页查看。
 */
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { desktopDeviceSummary } from '@/shared/utils/platform-label'
import { Message } from '@arco-design/web-vue'

import AppConfirmModal from '@/shared/components/AppConfirmModal.vue'
import {
  listDesktopDevices,
  revokeDesktopDevice,
  updateDesktopDevice,
} from '@/shared/services/desktop-device'
import type { DesktopDeviceItem } from '@/shared/services/desktop-device'
import { getErrorMessage } from '@/shared/utils/error'

const props = withDefaults(defineProps<{ visible?: boolean }>(), { visible: true })
const emit = defineEmits<{ (event: 'back'): void }>()

const { t } = useI18n()

const devices = ref<DesktopDeviceItem[]>([])
const loading = ref(false)
const error = ref(false)
const busyId = ref('')
const editingId = ref('')
const editingName = ref('')
const pendingUnbind = ref<DesktopDeviceItem | null>(null)
const unbinding = ref(false)

const statusLabel = (status?: string) => {
  if (status === 'online') return t('widget.devices.online')
  if (status === 'revoked') return t('widget.devices.revoked')
  return t('widget.devices.offline')
}

const load = async () => {
  loading.value = true
  error.value = false
  try {
    const resp = await listDesktopDevices()
    devices.value = resp.data || []
  } catch {
    devices.value = []
    error.value = true
  } finally {
    loading.value = false
  }
}

const startEdit = (device: DesktopDeviceItem) => {
  editingId.value = device.device_id
  editingName.value = device.name || ''
}

const cancelEdit = () => {
  editingId.value = ''
  editingName.value = ''
}

const saveName = async (device: DesktopDeviceItem) => {
  const name = editingName.value.trim()
  if (!name) {
    Message.warning(t('widget.devices.nameRequired'))
    return
  }
  busyId.value = device.device_id
  try {
    const resp = await updateDesktopDevice(device.device_id, { name })
    const updated = resp.data
    devices.value = devices.value.map((row) =>
      row.device_id === device.device_id ? { ...row, ...(updated || {}), name } : row,
    )
    cancelEdit()
    Message.success(t('widget.devices.saved'))
  } catch (err) {
    Message.error(getErrorMessage(err, t('widget.devices.renameFailed')))
  } finally {
    busyId.value = ''
  }
}

const setDefault = async (device: DesktopDeviceItem) => {
  busyId.value = device.device_id
  try {
    await updateDesktopDevice(device.device_id, { is_default: true })
    await load()
    Message.success(t('widget.devices.saved'))
  } catch (err) {
    Message.error(getErrorMessage(err, t('widget.devices.setDefaultFailed')))
  } finally {
    busyId.value = ''
  }
}

const askUnbind = (device: DesktopDeviceItem) => {
  pendingUnbind.value = device
}

const confirmUnbind = async () => {
  const device = pendingUnbind.value
  if (!device || unbinding.value) return
  unbinding.value = true
  try {
    await revokeDesktopDevice(device.device_id)
    pendingUnbind.value = null
    // 解绑后重新拉列表（而不是本地 filter）：同机旧身份会被服务端一并收敛、
    // 默认设备可能转移，只删本地这条会留下与后端不一致的列表。
    await load()
    Message.success(t('widget.devices.unbound'))
  } catch (err) {
    Message.error(getErrorMessage(err, t('widget.devices.unbindFailed')))
  } finally {
    unbinding.value = false
  }
}

watch(
  () => props.visible,
  (visible) => {
    if (visible) void load()
  },
)

onMounted(() => {
  if (props.visible) void load()
})
</script>

<style scoped>
.wd {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.wd-bar {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px 6px;
}
.wd-back {
  width: 28px;
  height: 28px;
  border-radius: 9px;
  border: 1px solid var(--aicss-border);
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
  color: var(--aicss-text-2);
  font: inherit;
  font-size: 14px;
  cursor: pointer;
}
.wd-title {
  flex: 1;
  font-size: 12.5px;
  font-weight: 800;
  color: var(--aicss-text);
}
.wd-refresh {
  border: 0;
  background: transparent;
  color: var(--aicss-accent-text);
  font: inherit;
  font-size: 11.5px;
  font-weight: 700;
  cursor: pointer;
}
.wd-refresh:disabled {
  opacity: 0.5;
}
.wd-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 6px 12px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.wd-state {
  margin: 20px 0;
  text-align: center;
  font-size: 11.5px;
  color: var(--aicss-muted);
}
.wd-state.is-error {
  color: var(--aicss-danger);
}
.wd-card {
  border: 1px solid var(--aicss-border-strong);
  border-radius: 14px;
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
  padding: 12px;
}
.wd-main {
  min-width: 0;
}
.wd-name {
  font-size: 12.5px;
  font-weight: 800;
  color: var(--aicss-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wd-sub {
  margin-top: 3px;
  font-size: 10.5px;
  color: var(--aicss-muted);
}
.wd-input {
  width: 100%;
  height: 32px;
  border-radius: 9px;
  border: 1px solid var(--aicss-border-strong);
  background: color-mix(in srgb, var(--aicss-surface-2) calc(100% * var(--wv-bg-fill, 1)), transparent);
  color: var(--aicss-text);
  padding: 0 10px;
  font: inherit;
  font-size: 12px;
  outline: none;
}
.wd-input:focus {
  border-color: var(--aicss-accent);
}
.wd-actions {
  display: flex;
  gap: 7px;
  margin-top: 10px;
}
.wd-btn {
  flex: 1;
  height: 30px;
  border-radius: 8px;
  font: inherit;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
}
.wd-btn:disabled {
  opacity: 0.5;
  cursor: default;
}
.wd-btn.ghost {
  border: 1px solid var(--aicss-border-strong);
  background: transparent;
  color: var(--aicss-text-2);
}
.wd-btn.main {
  border: 0;
  background: var(--aicss-accent);
  color: var(--color-white);
}
.wd-btn.danger {
  border: 1px solid var(--aicss-danger);
  background: transparent;
  color: var(--aicss-danger);
}
.wd-empty {
  margin: 28px 0;
  text-align: center;
}
.wd-empty-title {
  margin: 0;
  font-size: 13px;
  font-weight: 700;
  color: var(--aicss-text);
}
.wd-empty-hint {
  margin: 8px 0 0;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--aicss-muted);
}
</style>
