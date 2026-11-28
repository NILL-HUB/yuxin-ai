<script setup lang="ts">
/**
 * 客户端下载弹窗：桌面端 + Android App 平台卡片。
 *
 * 数据由 `GET /client-downloads` 提供，后台未配置的平台不渲染；入口组件
 * （ClientDownloadButton）在拉到可用平台前不展示，避免出现死按钮。
 */
import { computed } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'

import AppModal from '@/shared/components/AppModal.vue'
import type { ClientDownloadPlatform, ClientDownloads } from '@/shared/services/client-downloads'
import { copyTextToClipboard } from '@/shared/utils/clipboard'

const props = withDefaults(
  defineProps<{
    visible: boolean
    data: ClientDownloads | null
  }>(),
  { data: null },
)

const emit = defineEmits<{ (event: 'update:visible', value: boolean): void }>()

const { t } = useI18n()

const desktop = computed<ClientDownloadPlatform | null>(() =>
  props.data?.enabled && props.data.desktop.available ? props.data.desktop : null,
)
const android = computed<ClientDownloadPlatform | null>(() =>
  props.data?.enabled && props.data.android.available ? props.data.android : null,
)
const hasAny = computed(() => Boolean(desktop.value || android.value))

const formatSize = (bytes: number): string => {
  if (!bytes) return ''
  const mb = bytes / (1024 * 1024)
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb.toFixed(0)} MB`
}

const close = () => emit('update:visible', false)

const copyLink = async (url: string) => {
  const ok = await copyTextToClipboard(url)
  if (ok) {
    Message.success(t('downloads.copied'))
  } else {
    Message.error(t('downloads.copyFailed'))
  }
}
</script>

<template>
  <AppModal
    :visible="visible"
    :title="t('downloads.title')"
    width="560px"
    hide-footer
    @update:visible="emit('update:visible', $event)"
  >
    <p class="dl-subtitle">{{ t('downloads.subtitle') }}</p>

    <div v-if="hasAny" class="dl-grid">
      <section v-if="desktop" class="dl-card">
        <div class="dl-icon dl-icon--desktop" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="4" width="18" height="12" rx="2" />
            <path d="M8 20h8M12 16v4" />
          </svg>
        </div>
        <div class="dl-body">
          <h4>{{ t('downloads.desktopTitle') }}</h4>
          <p>{{ t('downloads.desktopDesc') }}</p>
          <div class="dl-meta">
            <span v-if="desktop.version" class="dl-badge">
              {{ t('downloads.version', { version: desktop.version }) }}
            </span>
            <span v-if="desktop.size" class="dl-badge">
              {{ t('downloads.size', { size: formatSize(desktop.size) }) }}
            </span>
          </div>
        </div>
        <div class="dl-actions">
          <a class="dl-download" :href="desktop.url" target="_blank" rel="noopener noreferrer">
            {{ t('downloads.download') }}
          </a>
          <button type="button" class="dl-copy" @click="copyLink(desktop.url)">
            {{ t('downloads.copyLink') }}
          </button>
        </div>
      </section>

      <section v-if="android" class="dl-card">
        <div class="dl-icon dl-icon--android" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <rect x="7" y="3" width="10" height="18" rx="2.5" />
            <path d="M11 18h2" />
          </svg>
        </div>
        <div class="dl-body">
          <h4>{{ t('downloads.androidTitle') }}</h4>
          <p>{{ t('downloads.androidDesc') }}</p>
          <div class="dl-meta">
            <span v-if="android.version" class="dl-badge">
              {{ t('downloads.version', { version: android.version }) }}
            </span>
          </div>
        </div>
        <div class="dl-actions">
          <a class="dl-download" :href="android.url" target="_blank" rel="noopener noreferrer">
            {{ t('downloads.download') }}
          </a>
          <button type="button" class="dl-copy" @click="copyLink(android.url)">
            {{ t('downloads.copyLink') }}
          </button>
        </div>
      </section>
    </div>

    <p v-else class="dl-empty">{{ t('downloads.empty') }}</p>
  </AppModal>
</template>

<style scoped>
.dl-subtitle {
  margin: -4px 0 16px;
  color: var(--aicss-muted);
  font-size: 13px;
}

.dl-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 12px;
}

.dl-card {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 12px;
  padding: 16px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-lg);
  background: var(--aicss-surface);
  transition: border-color 0.18s ease, box-shadow 0.18s ease;
}

.dl-card:hover {
  border-color: var(--aicss-border-strong);
  box-shadow: var(--aicss-shadow-card);
}

.dl-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  flex: 0 0 auto;
  border-radius: var(--aicss-radius);
}

.dl-icon svg {
  width: 24px;
  height: 24px;
}

.dl-icon--desktop {
  color: var(--aicss-accent-text);
  background: var(--aicss-accent-soft);
}

.dl-icon--android {
  color: var(--aicss-success);
  background: var(--aicss-success-soft);
}

.dl-body {
  flex: 1 1 180px;
  min-width: 0;
}

.dl-body h4 {
  margin: 1px 0 4px;
  color: var(--aicss-text);
  font-size: 14px;
  font-weight: 600;
}

.dl-body p {
  margin: 0;
  color: var(--aicss-muted);
  font-size: 12.5px;
  line-height: 1.5;
}

.dl-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.dl-badge {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--aicss-bg-subtle);
  color: var(--aicss-text-2);
  font-size: 11px;
  line-height: 1.6;
}

.dl-actions {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
}

.dl-download {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 88px;
  padding: 7px 14px;
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-accent);
  color: #fff;
  font-size: 13px;
  font-weight: 500;
  text-decoration: none;
  transition: filter 0.18s ease;
}

.dl-download:hover {
  filter: brightness(1.05);
  color: #fff;
}

.dl-copy {
  border: none;
  background: transparent;
  color: var(--aicss-muted);
  font-size: 12px;
  cursor: pointer;
}

.dl-copy:hover {
  color: var(--aicss-text);
}

.dl-empty {
  padding: 28px 0;
  color: var(--aicss-muted);
  font-size: 13px;
  text-align: center;
}
</style>
